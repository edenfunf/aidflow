"""Privacy transformation between the internal and the public view
(modules: privacy_mask, personal_data_redaction).

Rules, all deterministic:
  - names, contacts, reporter keys and raw payloads never appear in public output;
  - public coordinates are coarsened to 3 decimals (≈110 m);
  - public addresses keep the road / village level only ("中正路123號" → "中正路一帶");
  - free text has phone numbers / e-mails / national IDs / LINE ids / house
    numbers redacted (best effort: patterns, not understanding).
"""
from __future__ import annotations

import hashlib
import re
import secrets
from functools import lru_cache

from app.core.config import settings
from app.utils.geo import round_coord

# development-only fallback: a configured salt is required outside development
# (see settings.startup_problems), so this never applies to a real deployment
_EPHEMERAL_SALT = secrets.token_urlsafe(32)

# Every quantifier below is bounded. These patterns run on text an anonymous
# visitor wrote, on every public read: an open-ended ``+`` or ``\s*`` in front of
# something that is not there makes the search quadratic in the text length
# (2000 characters used to cost 20 ms each). See test_load_security.py for the ceiling.
_SP = r"\s{0,3}"
# Arabic digits or Chinese numerals, everyday or formal (「一二三號」「壹貳參號」 are
# house numbers too); 号 is the simplified 號
_NUM = r"[\d〇零一二三四五六七八九十百壹貳參叁肆伍陸柒捌玖拾佰廿卅]{1,10}"
_HOUSE_NO_RE = re.compile(rf"(?s){_NUM}(?:{_SP}[-之]{_SP}{_NUM})?{_SP}[號号].*$")
_LANE_ALLEY_RE = re.compile(rf"{_NUM}{_SP}[巷弄](?:{_NUM}{_SP}[巷弄])?")
_FLOOR_RE = re.compile(rf"(?s){_NUM}{_SP}樓.*$")
# 鄰 narrows an address to a handful of households (but not 「三鄰居」「一鄰近…」)
_NEIGHBOURHOOD_RE = re.compile(rf"{_NUM}{_SP}鄰(?![居近接])")
# Runs of digits that look like a phone number to the two patterns below and are
# not one: 「09/03 0830」, 「0903 0830-0915」, 「0.35/0.40/0.55」. Tried first at every
# position. Kept only when complete: no further digit follows (so an unusually
# grouped number such as 「0912 1234 56」 still counts as a phone number), or what
# follows is a whole phone number of its own, mobile or landline — otherwise the
# phone patterns would spend their digits on the date and leave the rest readable.
_SEP = r"[-\s./·‧‐‑–—]"
_PHONE_SEPARATED = (
    rf"(?:[(（]\s{{0,3}})?(?:(?:\+|00)?886|0){_SEP}?\d(?:{_SEP}?\d){{0,2}}\s{{0,3}}[)）]?"
    rf"(?:{_SEP}?\d){{6,9}}(?!\d)"
)
_CLOCK = r"(?:[01]\d|2[0-3])[0-5]\d"
_DAY = r"(?:0[1-9]|[12]\d|3[01])"
_DATE_SEPARATED = rf"(?:(?:(?:1\d{{2}}|20\d{{2}})[/.\-])?(?:0?[1-9]|1[0-2])/{_DAY}|(?:1\d{{2}}|20\d{{2}})[.\-](?:0[1-9]|1[0-2])[.\-]{_DAY})"
_DATE = rf"(?:0[1-9]{_DAY}|{_DATE_SEPARATED})"
_TO = r"(?:\s{0,2}[-~〜～–—]\s{0,2}|\s{1,2})"
_LEAD = r"[-\s~〜～–—]{1,3}"
_NOT_PHONE = (
    rf"(?<!\d)(?<!\d[./])(?:(?:{_DATE}\s{{1,3}}{_CLOCK}(?:{_TO}{_CLOCK})?|{_CLOCK}{_TO}{_CLOCK}"
    r"|0\.\d{1,3}(?:[/ ]\d{1,2}\.\d{1,3}){1,20})"
    rf"(?:(?={_LEAD}{_PHONE_SEPARATED})|(?![-\s./·‧‐‑–—~〜～(（]{{0,3}}\d))"
    # a date or a time alone, right before a whole number
    rf"|(?:{_DATE_SEPARATED}|(?:0?[1-9]|1[0-2])[.\-]{_DAY}(?:\s{{1,3}}{_CLOCK})?|{_CLOCK})(?={_LEAD}{_PHONE_SEPARATED}))"
)
# When the digits of something else were taken for the start of a number, its last
# group is still joined to the match by a dash or the like: it goes as well.
_PHONE_REST = r"(?:(?:\s{0,2}[-–—]\s{0,2}|[./·‧‐‑])\d{3,8}(?!\d)){0,2}"
# Taiwanese mobile / landline numbers with any dash or space grouping, with or
# without brackets around the area code: 0912-345-678, (049)222-2106, +886 912 345 678
_PHONE_RE = re.compile(
    rf"(?P<keep>{_NOT_PHONE})|"
    r"(?<!\d)(?:[(（]\s{0,3})?(?:(?:\+|00)?886[-\s]?|0[-\s]?)\d(?:[-\s]?\d){0,2}\s{0,3}[)）]?(?:[-\s]?\d){6,9}(?!\d)"
    rf"{_PHONE_REST}"
)
# The same with dots, slashes or typographic dashes as separators (0912.345.678,
# 0912/345/678, 0912–345–678). Not started in the middle of a decimal number or
# a date, so 「24.0235 121.1572」 and 「115/09/03 0830」 stay readable.
_PHONE_SEPARATED_RE = re.compile(rf"(?P<keep>{_NOT_PHONE})|(?<!\d)(?<!\d[./]){_PHONE_SEPARATED}{_PHONE_REST}")
# limits of RFC 5321: 64 characters before the @, 63 per domain label. Searched
# from the @ outwards (redact_emails), so text without one costs nothing.
_EMAIL_DOMAIN_RE = re.compile(r"@[\w-]{1,63}(?:\.[\w-]{1,63}){1,8}")
_EMAIL_LOCAL_RE = re.compile(r"[\w.+-]{1,64}\Z")
_TW_ID_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z][12]\d{8}(?!\d)")
# 居留證 (two letters + 8 digits, or the newer letter + 8/9 + 8 digits)
_ARC_RE = re.compile(r"(?<![A-Za-z0-9])[A-Za-z](?:[A-Da-d]|[89])\d{8}(?!\d)")
# 「屋主王小明」 without a colon: only a common surname that does not also start
# everyday words, and only when the name ends there — 「屋主已撤離」 is a status
_SURNAME = "王李張劉陳楊趙吳徐孫朱胡郭羅鄭梁謝宋鄧韓馮曹曾彭蕭蔡潘袁董蘇葉呂魏蔣杜丁沈姚盧傅鍾崔廖范汪邱賴詹"
_NAME_HINT_RE = re.compile(
    rf"(我是|我叫|我的名字是|聯絡人|連絡人|姓名){_SP}[:：]?{_SP}[一-鿿]{{2,4}}"
    rf"|(敝姓){_SP}[一-鿿]{{1,3}}"
    rf"|(屋主|住戶|報案人|通報人){_SP}[:：]{_SP}[一-鿿]{{2,4}}"
    rf"|(屋主|住戶|報案人|通報人){_SP}(?:是|為|叫)?(?:[{_SURNAME}][一-鿿]{{1,2}}|[{_SURNAME}])(?=先生|小姐|女士|太太|[^一-鿿]|$)"
)
# with a colon anything may follow; without one only something that reads as an
# id (「LINE ID wang123」, 「Line wang123」) — 「line 群組」 and 「power line down」 do not
_LINE_ID_RE = re.compile(
    rf"(?i)(?<![a-z])(line{_SP}(?:id)?|賴){_SP}(?:[:：]{_SP}[\w.@\-]{{2,40}}"
    rf"|[是為]?{_SP}(?=[a-z0-9._@\-]{{0,39}}[0-9_])[a-z0-9._@\-]{{3,40}})"
    rf"|(line{_SP}id){_SP}[是為]?{_SP}[a-z0-9._@\-]{{3,40}}"
)
# a house number inside free text: only after a street word, so 「國道6號」 or
# 「3號橋」 stay readable
_TEXT_HOUSE_NO_RE = re.compile(
    rf"(?<=[路街段巷弄村里鄰]){_SP}{_NUM}(?:{_SP}[-之]{_SP}{_NUM})?{_SP}[號号](?:{_SP}之{_SP}{_NUM})?"
    rf"(?:{_SP}{_NUM}{_SP}樓(?:{_SP}之{_SP}{_NUM})?)?"
)
REDACTED = "[已遮蔽]"


# Full-width digits, letters and the few symbols the patterns rely on, folded
# one character to one character (０９１２ → 0912, ＠ → @). Chinese punctuation is
# left alone, so the text reads as the reporter wrote it.
_FOLD = {cp: cp - 0xFEE0 for cp in (*range(0xFF10, 0xFF1A), *range(0xFF21, 0xFF3B), *range(0xFF41, 0xFF5B))}
_FOLD.update({ord("＠"): "@", ord("＋"): "+", ord("－"): "-", ord("．"): ".", ord("＿"): "_", ord("\u3000"): " "})


def _normalise(text: str) -> str:
    return text.translate(_FOLD)


def reporter_key(contact: str | None, client_key: str | None) -> str | None:
    """Opaque identity for unique-reporter counting. Prefers the contact (the
    same person on two devices is still one person), then the device key."""
    basis = (contact or "").strip() or (client_key or "").strip()
    if not basis:
        return None
    salt = settings.REPORTER_HASH_SALT.strip() or _EPHEMERAL_SALT
    digest = hashlib.sha256(f"{salt}:{basis}".encode("utf-8")).hexdigest()
    return digest[:32]


def mask_address(address: str | None) -> str | None:
    """Road / village level only, and never a phone number, e-mail address or
    ID that was typed into the address box."""
    if not address:
        return None
    text = _normalise(address).strip()
    original = text
    text = _FLOOR_RE.sub("", text)
    text = _HOUSE_NO_RE.sub("", text)
    text = _LANE_ALLEY_RE.sub("", text)
    text = _NEIGHBOURHOOD_RE.sub("", text)
    text = text.rstrip(" \t\r\n\u3000,，。").strip()
    if not text:
        return None
    if text != original and not text.endswith(("一帶", "附近", "路段")):
        text = f"{text}一帶"
    return redact_text(text)


# Public addresses are allow-listed to an administrative area or street.
# Free-form landmarks, mileposts, household names and bare street numbers
# after that boundary are not safe just because they omit the word 號.
_ROAD = re.compile(r"^([一-鿿]{1,40}?(?:路|街|大道)(?:[一二三四五六七八九十\d]{1,3}段)?|"
                   r"[一-鿿]{0,32}(?:台|臺|投|縣道|省道|國道)\d{1,3}[甲乙丙丁]?線?)")
_AREA = re.compile(r"^([一-鿿]{1,30}(?:村|里|鄉|鎮|區|市|縣))")
_COORDINATE = re.compile(r"(?<!\d)(?:1[12]\d|2\d)\.\d{4,}")
_DETAIL = re.compile(rf"{_NUM}{_SP}[巷弄樓]|(?<=[街路段巷弄村里]){_SP}\d{{1,6}}(?:[-之]\d{{1,6}})?(?![\d段公米公里台輛人])")


def public_address(address: str | None) -> str | None:
    masked = mask_address(address)
    if not masked:
        return None
    match = _ROAD.match(masked) or _AREA.match(masked)
    return f"{match[1]}一帶" if match else None


def public_text(value: str | None) -> str | None:
    text = redact_text(value)
    return _DETAIL.sub(REDACTED, _COORDINATE.sub(REDACTED, text)) if text else text


def public_coords(lat: float | None, lon: float | None) -> tuple[float | None, float | None]:
    if lat is None or lon is None:
        return None, None
    return round_coord(lat), round_coord(lon)


def redact_emails(text: str) -> str:
    parts: list[str] = []
    done = 0
    for domain in _EMAIL_DOMAIN_RE.finditer(text):
        local = _EMAIL_LOCAL_RE.search(text[max(done, domain.start() - 64):domain.start()])
        if local is None:
            continue
        parts += [text[done:domain.start() - len(local.group())], REDACTED]
        done = domain.end()
    parts.append(text[done:])
    return "".join(parts)


def redact_text(text: str | None) -> str | None:
    """Best-effort removal of contact details from free text. Patterns only:
    a name written without any cue (「王小明家淹水」) cannot be recognised."""
    if not text:
        return text
    return _redact(text)


# The same texts are redacted again on every public read. 8192 entries cover
# the largest map (5000 reports); bounded, in memory only.
@lru_cache(maxsize=8192)
def _redact(text: str) -> str:
    out = redact_emails(_normalise(text))
    out = _LINE_ID_RE.sub(lambda m: (m.group(1) or m.group(2)).rstrip() + "：" + REDACTED, out)
    out = _TW_ID_RE.sub(REDACTED, out)
    out = _ARC_RE.sub(REDACTED, out)
    out = _PHONE_RE.sub(lambda m: m["keep"] or REDACTED, out)
    out = _PHONE_SEPARATED_RE.sub(lambda m: m["keep"] or REDACTED, out)
    out = _TEXT_HOUSE_NO_RE.sub(REDACTED, out)
    out = _NEIGHBOURHOOD_RE.sub(REDACTED, out)
    out = _NAME_HINT_RE.sub(lambda m: (m.group(1) or m.group(2) or m.group(3) or m.group(4)) + REDACTED, out)
    return out


def would_redact(text: str | None) -> bool:
    """True when ``redact_text`` hides something in ``text``."""
    return bool(text) and redact_text(text) != _normalise(text)


def public_town(town: str | None) -> str | None:
    """Township as shown publicly. New reports only store a township of the
    platform's county (see report_service); rows written before that rule may
    hold free text, so the same redaction applies on the way out."""
    if not town:
        return town
    return (public_text(town) or "")[:50] or None


def public_report_properties(report) -> dict:
    """Properties safe for the public map / list. No PII, coarse location."""
    lat, lon = public_coords(report.lat, report.lon)
    return {
        "report_id": str(report.id),
        "category": report.category,
        "severity": report.triage_severity,
        "status": report.status,
        "town": public_town(report.town),
        "location_label": public_address(report.address),
        "description": public_text(report.description),
        "reporter_role": report.reporter_role,
        "photo_count": report.photo_count,
        "case_id": str(report.case_id) if report.case_id else None,
        "cluster_id": str(report.cluster_id) if report.cluster_id else None,
        "created_at": report.created_at.isoformat() if report.created_at else None,
        "lat": lat,
        "lon": lon,
    }
