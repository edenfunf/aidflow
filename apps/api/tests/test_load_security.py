"""What one anonymous sender can make this server spend: memory and waiting
time per photo, CPU per line of free text. Plus the locks that keep parallel
requests honest (login, LINE settings, demo housekeeping, EMIC filing)."""
from __future__ import annotations

import io
import os
import subprocess  # nosec B404 — runs this interpreter with a fixed script, no shell
import sys
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import select, text

from app.connectors import line
from app.core.config import settings
from app.db.database import SessionLocal, engine
from app.db.models import EventOutbox, IncidentCase, Platform, Report, ReportPhoto, User
from app.services import (
    auth_service,
    case_service,
    demo_seed_service,
    line_service,
    media_service,
    platform_service,
    presenters,
    privacy_service,
    report_service,
)
from app.services.case_service import CaseActionError
from tests import throwaway

API_DIR = Path(media_service.__file__).resolve().parents[2]


def _png(size=(64, 48)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, 7).save(out, "PNG")
    return out.getvalue()


def _report(client, slug: str, **over) -> dict:
    body = {"category": "flooding", "lat": 24.05, "lon": 121.15, "client_key": uuid.uuid4().hex, **over}
    resp = client.post(f"/v1/public/platforms/{slug}/reports", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _new_platform(client) -> dict:
    resp = client.post("/v1/platforms", json={"name": f"測試平台-{os.urandom(3).hex()}", "hazards": ["flood"],
                                              "county": "南投縣", "towns": ["埔里鎮"], "publish": True})
    assert resp.status_code == 201, resp.text
    return resp.json()


def _case(client, slug: str) -> str:
    lat = 24.0 + int.from_bytes(os.urandom(2), "big") / 1e6
    _report(client, slug, lat=lat)
    return _report(client, slug, lat=lat)["case_id"]


def _db_says(sql: str, **params):
    with SessionLocal() as db:
        return db.execute(text(sql), params).scalar()


# ── memory ──────────────────────────────────────────────────────────────
_MEMORY_PROBE = """
import io, sys, threading
from PIL import Image
from app.core.memory import keep_large_blocks_out_of_arenas
fixed = keep_large_blocks_out_of_arenas()
from app.services import media_service

def rss():
    with open("/proc/self/status") as fh:
        return next(int(line.split()[1]) for line in fh if line.startswith("VmRSS")) // 1024

data = open(sys.argv[1], "rb").read()
media_service._DECODE_WAIT_SECONDS = 110
before, hold = rss(), threading.Event()
done = threading.Semaphore(0)

def work():
    media_service.prepare(data)
    done.release()
    hold.wait()          # the worker thread stays alive, as in the web server

for _ in range(10):
    threading.Thread(target=work, daemon=True).start()
for _ in range(10):
    done.acquire(timeout=110)
print(int(fixed), rss() - before)
"""


@pytest.mark.skipif(not sys.platform.startswith("linux"), reason="reads /proc; the allocator setting is glibc's")
def test_memory_of_decoded_photos_goes_back_to_the_system(tmp_path):
    """24 MP screenshots decoded on ten worker threads must not stay resident in
    one malloc arena per thread."""
    sample = tmp_path / "big.png"
    Image.new("RGB", (6000, 4000), (10, 20, 30)).save(sample, "PNG")
    env = {k: v for k, v in os.environ.items() if not k.startswith("MALLOC_")}  # the code's own call has to do it
    # fixed script, this interpreter, no shell
    done = subprocess.run([sys.executable, "-c", _MEMORY_PROBE, str(sample)], capture_output=True, text=True,  # nosec B603
                          timeout=240, cwd=API_DIR, env={**env, "PYTHONPATH": str(API_DIR)})
    assert done.returncode == 0, done.stderr
    fixed, kept = done.stdout.split()
    if fixed != "1":
        pytest.skip("this C library has no mallopt")
    assert int(kept) < 150, f"{kept} MiB still resident after the decodes"


def test_the_server_fixes_the_allocator_thresholds_at_start():
    source = (API_DIR / "main.py").read_text(encoding="utf-8")
    assert "keep_large_blocks_out_of_arenas()" in source
    dockerfile = API_DIR / "Dockerfile"
    if dockerfile.is_file():
        lines = dockerfile.read_text(encoding="utf-8")
        assert "MALLOC_MMAP_THRESHOLD_=" in lines and "MALLOC_TRIM_THRESHOLD_=" in lines


# ── uploads wait for the decoder, never with the database ───────────────
def test_waiting_uploads_hold_no_connection_and_the_rest_is_told_to_retry(client, platform, monkeypatch):
    uploads = []
    for i in range(media_service.MAX_CONCURRENT_UPLOADS + 6):
        made = _report(client, platform["slug"], lat=23.9 + i * 0.01)
        uploads.append((f"/v1/public/reports/{made['report_id']}/photos", {"X-Upload-Token": made["upload_token"]}))
    gate, busy = threading.Event(), threading.Semaphore(0)
    real = media_service._transcode

    def slow(img, fmt):
        busy.release()
        assert gate.wait(30)
        return real(img, fmt)

    monkeypatch.setattr(media_service, "_transcode", slow)
    monkeypatch.setattr(media_service, "_DECODE_WAIT_SECONDS", 30.0)
    data = _png()

    def upload(target):
        return client.post(target[0], headers=target[1], files={"file": ("a.png", io.BytesIO(data), "image/png")})

    with ThreadPoolExecutor(len(uploads)) as pool:
        futures = [pool.submit(upload, u) for u in uploads]
        try:
            for _ in range(media_service._DECODERS):
                assert busy.acquire(timeout=20)
            # the ones that were not admitted are answered at once …
            deadline = time.monotonic() + 20
            while sum(f.done() for f in futures) < 6 and time.monotonic() < deadline:
                time.sleep(0.05)
            refused = [f.result() for f in futures if f.done()]
            assert len(refused) == 6
            assert all(r.status_code == 503 and r.headers["retry-after"] == "10" for r in refused)
            # … the admitted ones hold neither a connection nor a row …
            deadline = time.monotonic() + 5
            while engine.pool.checkedout() and time.monotonic() < deadline:
                time.sleep(0.05)
            assert engine.pool.checkedout() == 0
            # … and everybody else is served meanwhile
            started = time.monotonic()
            assert client.get(f"/v1/public/platforms/{platform['slug']}").status_code == 200
            assert time.monotonic() - started < 3
        finally:
            gate.set()
        codes = sorted(f.result().status_code for f in futures)
    assert codes == [201] * media_service.MAX_CONCURRENT_UPLOADS + [503] * 6


def test_a_photo_that_will_be_refused_anyway_is_not_decoded(client, platform, monkeypatch):
    made = _report(client, platform["slug"])
    url, token = f"/v1/public/reports/{made['report_id']}/photos", {"X-Upload-Token": made["upload_token"]}
    for _ in range(5):
        assert client.post(url, headers=token, files={"file": ("a.png", io.BytesIO(_png()), "image/png")}).status_code == 201
    monkeypatch.setattr(media_service, "prepare", lambda *a, **k: pytest.fail("decoded"))
    assert client.post(url, headers=token, files={"file": ("a.png", io.BytesIO(_png()), "image/png")}).status_code == 400


def test_parallel_photos_for_one_report_still_stop_at_five(client, platform):
    made = _report(client, platform["slug"])
    url, token = f"/v1/public/reports/{made['report_id']}/photos", {"X-Upload-Token": made["upload_token"]}
    data = _png()
    with ThreadPoolExecutor(10) as pool:
        codes = sorted(r.status_code for r in pool.map(
            lambda _: client.post(url, headers=token, files={"file": ("a.png", io.BytesIO(data), "image/png")}), range(10)))
    assert codes == [201] * 5 + [400] * 5
    with SessionLocal() as db:
        assert len(db.scalars(select(ReportPhoto).where(ReportPhoto.report_id == uuid.UUID(made["report_id"]))).all()) == 5


def test_community_report_decodes_once_and_loses_no_photo(client, platform, monkeypatch, helper_submission):
    slug = platform["slug"]
    case_id = _case(client, slug)
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"}).status_code == 200
    calls = []
    real = media_service._transcode
    monkeypatch.setattr(media_service, "_transcode", lambda img, fmt: (calls.append(engine.pool.checkedout()), real(img, fmt))[1])
    url = f"/v1/public/platforms/{slug}/cases/{case_id}/community-report"
    files = [("files", (f"{i}.png", io.BytesIO(_png()), "image/png")) for i in range(2)]
    resp = client.post(url, **helper_submission(files))
    assert resp.status_code == 201 and resp.json()["photos"] == 3, resp.text
    assert len(calls) == 3                                  # used to be six: every photo twice
    assert calls == [0, 0, 0]                               # and with a connection held


def test_agency_photo_is_decoded_without_a_connection(client, platform, monkeypatch):
    case_id = _case(client, platform["slug"])
    held = []
    real = media_service._transcode
    monkeypatch.setattr(media_service, "_transcode", lambda img, fmt: (held.append(engine.pool.checkedout()), real(img, fmt))[1])
    resp = client.post(f"/v1/cases/{case_id}/photos", files={"file": ("a.png", io.BytesIO(_png()), "image/png")},
                       data={"kind": "scene"})
    assert resp.status_code == 201 and held == [0], resp.text


# ── redaction cost ──────────────────────────────────────────────────────
_SHAPES = ["淹", "a", "1", "一", " ", "　", "@", "a@", "a.", "a@a.", "我是 ", "line ", "賴 ", "0", "09", "0-", "0.", "0/", "(",
           "09/03 0830 049-", "0903 0830 02 2345 ", "09/03 0830 (", "2026-09-03 0912-345-", "0.35/0.40 ", "0830-0930 ", "0912345678-",
           "( ", "路1", "路 ", "1-", "1號", "1 樓", "1鄰", "十鄰 ", "A1", "住戶王", "屋主 ", "886", "姓名:", "_", "-"]


@pytest.mark.parametrize("func,length", [(privacy_service.redact_text, 2000), (privacy_service.mask_address, 300)])
def test_redaction_cost_does_not_explode_with_the_text(func, length):
    """Every public read redacts what anonymous visitors wrote. 2000 characters
    without punctuation used to cost 20–27 ms each: 200 such reports made one
    list request take seconds."""
    slow = {}
    for shape in _SHAPES:
        run = (shape * length)[:length]
        for sample in (run, run[:-1] + "x", "我是" + run[:-3] + "x", run[:-6] + "@a.bcd", "路" + run[:-1]):
            best = 1.0
            for _ in range(5):
                privacy_service._redact.cache_clear()
                started = time.perf_counter()
                func(sample)
                best = min(best, time.perf_counter() - started)
            if best > 0.005:
                slow[shape] = round(best * 1000, 1)
    assert not slow, f"milliseconds per call: {slow}"


def test_public_report_list_stays_fast_with_hostile_descriptions(client, platform, monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_CACHE_SECONDS", 0)
    with SessionLocal() as db:
        pid = uuid.UUID(platform["id"])
        for i in range(200):
            db.add(Report(platform_id=pid, category="flooding", description=chr(0x4E00 + i) * 2000, severity="low",
                          triage_severity="low", reporter_role="citizen", status="received", source="web", raw_payload={}))
        db.commit()
    privacy_service._redact.cache_clear()
    started = time.perf_counter()
    resp = client.get(f"/v1/public/platforms/{platform['slug']}/reports", params={"limit": 200})
    took = time.perf_counter() - started
    assert resp.status_code == 200 and len(resp.json()["items"]) == 200
    assert took < 1.5, f"{took:.2f} s"                      # used to be about 5 s


def test_public_report_list_is_served_from_the_short_cache(client, platform, monkeypatch):
    monkeypatch.setattr(settings, "PUBLIC_CACHE_SECONDS", 30)
    url = f"/v1/public/platforms/{platform['slug']}/reports"
    _report(client, platform["slug"], description="第一筆")
    assert client.get(url).json()["total"] == 1
    calls = []
    real = report_service.list_reports
    monkeypatch.setattr(report_service, "list_reports", lambda *a, **k: (calls.append(1), real(*a, **k))[1])
    assert client.get(url).json()["total"] == 1 and calls == []
    _report(client, platform["slug"], description="第二筆", lat=23.8)   # a write shows at once
    assert client.get(url).json()["total"] == 2 and calls == [1]


# ── redaction coverage ──────────────────────────────────────────────────
@pytest.mark.parametrize("raw,gone", [
    ("請打 0912.345.678", "678"), ("0912/345/678", "678"), ("0912–345–678", "678"), ("00886912345678", "678"),
    ("電話1.0912345678", "0912"), ("049.222.2106", "2106"), ("LINE ID wang123", "wang123"), ("Line wang123", "wang123"),
    ("加賴 wang123", "wang123"), ("信義村5鄰", "5鄰"), ("中正路123号", "123"), ("中正路壹貳參號", "壹貳參"),
    ("屋主王小明", "王小明"), ("報案人 陳大文先生", "陳大文"), ("信箱foo.bar@gmail.com", "gmail"),
    ("x" * 70 + "@example.org", "example"),
])
def test_more_ways_to_write_contact_details_are_redacted(raw, gone):
    out = privacy_service.redact_text(raw)
    assert gone not in out and privacy_service.REDACTED in out


@pytest.mark.parametrize("kept", [
    "24.0235 121.1572", "24.0235, 121.1572", "115/09/03 0830 開始淹水", "國道6號與3號橋", "line 群組已通知", "power line down here",
    "屋主已經撤離", "住戶高樓受困", "三鄰居受困", "賴先生受困", "參考陸橋旁", "台14甲線18K+500",
    # a date or a time of day, and gauge readings, are not phone numbers
    "09/03 0830 積水 30 公分", "0903 0830 0915 道路中斷", "09/03 0830-0915 封路", "115/09/03 0830-0915 封路", "10/03 0830-0915 封路",
    "2026-09-03 0830 積水", "0830-0930 單線通行", "水位 0.35/0.40/0.55 m", "水位 0.35 0.40 0.55 0.61 m",
])
def test_ordinary_descriptions_stay_readable(kept):
    assert privacy_service.redact_text(kept) == kept


@pytest.mark.parametrize("raw", [
    "0912 1234 56", "0912 1234-56", "0912 0830 45", "0912-0830-45", "0912/0830/45", "0912 1234 5678",
    "(049) 222-0830", "04 2234-1234", "0.9.1.2.3.4.5.6.7.8", "09.12/34.56/78", "0800-000-123", "02/2234/1234",
])
def test_phone_numbers_that_resemble_a_time_are_still_redacted(raw):
    out = privacy_service.redact_text(f"請打 {raw} 謝謝")
    assert out.startswith("請打 [已遮蔽]") and not any(ch.isdigit() for ch in out), out


def test_a_phone_number_after_a_date_and_time_is_still_redacted():
    for raw in ("09/03 0830 電話 0912345678", "0903 0830 0912345678", "0903 0830 0912 345678", "0903 0830 0912-345-678", "0830-0930 0912-345-678",
                "水位 0.35/0.40/0.55 電話 0912.345.678", "0.35/0.40/0912345678"):
        out = privacy_service.redact_text(raw)
        assert "345" not in out and "678" not in out, (raw, out)


_NUMBERS = ("049-2222106", "(049)2222106", "(049) 222-2106", "049 222 2106", "0492222106", "049.222.2106", "049/222/2106",
            "049–222–2106", "02-2345-6789", "02 2345 6789", "(02)2345-6789", "04 2234 1234", "037-123456", "0836-25131",
            "089 345 106", "08-7320415", "+886-49-2222106", "0800-000-123", "0912.345.678", "0912 345 678")


@pytest.mark.parametrize("when", ["09/03 0830", "9/3 0830", "0903 0830", "115/09/03 0830", "2026-09-03 0830", "115.09.03 0830",
                                  "09/03 0830-0915", "0903 0830 0915", "0830-0930", "09-03 0830", "2026-09-03", "09/03", "0830"])
def test_a_landline_right_after_a_date_and_time_is_redacted_whole(when):
    """The digits of the date used to be taken for the start of the number, and
    the last group of the real number stayed readable (「09/[已遮蔽]-2222106」)."""
    for number in _NUMBERS:
        for gap in (" ", "  ", "　", "\n", " - ", "，", "電話"):
            out = privacy_service.redact_text(f"{when}{gap}{number} 謝謝")
            after = out.split(privacy_service.REDACTED)[-1]
            assert privacy_service.REDACTED in out and after == " 謝謝", (when, gap, number, out)


@pytest.mark.parametrize("raw,shown", [
    ("09/03 0830 049-2222106 道路中斷", "09/03 0830 [已遮蔽] 道路中斷"),
    ("09/03 0830-0915 (049)222-2106", "09/03 0830-0915 [已遮蔽]"),
    ("2026-09-03 02-2345-6789", "2026-09-03 [已遮蔽]"),
    ("09/03 0830 049 - 2222106", "09/[已遮蔽]"),
    ("0903 0830 0904 0915 淹水", "0903 0830 0904 0915 淹水"),
    ("09/03 0830 0.35/0.40/0.55 m", "09/03 0830 0.35/0.40/0.55 m"),
])
def test_the_date_itself_stays_readable_next_to_a_phone_number(raw, shown):
    assert privacy_service.redact_text(raw) == shown


def test_mask_address_handles_simplified_formal_and_multi_line_house_numbers():
    for raw in ("中正路123号", "中正路壹號", "中正路123號\n二樓後棟", "中正路 12 樓\n室"):
        assert privacy_service.mask_address(raw) == "中正路一帶", raw


def test_a_description_with_personal_data_counts_as_personal_data(client, platform):
    plain = _report(client, platform["slug"], description="路面積水", lat=23.7)
    telling = _report(client, platform["slug"], description="我叫王小明 0912345678", lat=23.6)
    with SessionLocal() as db:
        assert not presenters.has_pii(db.get(Report, uuid.UUID(plain["report_id"])))
        assert presenters.has_pii(db.get(Report, uuid.UUID(telling["report_id"])))
    # full-width digits are folded for display; that alone hides nothing
    assert not privacy_service.would_redact("積水約５０公分") and privacy_service.would_redact("０９１２３４５６７８")


def test_the_town_as_typed_is_not_kept(client, platform):
    made = _report(client, platform["slug"], town="我叫王大明 0912345678")
    raw = _db_says("SELECT raw_payload::text FROM reports WHERE id = :id", id=made["report_id"])
    assert "town" not in raw and "王大明" not in raw
    assert _report(client, platform["slug"], town="仁愛鄉", lat=23.5)["report_id"]


# ── parallel logins ─────────────────────────────────────────────────────
@pytest.mark.parametrize("exists", [True, False])
def test_parallel_logins_for_one_name_queue_whether_or_not_it_exists(client, monkeypatch, exists):
    name = f"test-par-{uuid.uuid4().hex[:8]}"
    if exists:
        with SessionLocal() as db:
            db.add(User(username=name, display_name="x", role="officer", password_hash=auth_service.hash_password(throwaway.strong())))
            db.commit()
    monkeypatch.setattr(settings, "AUTH_MAX_FAILED_ATTEMPTS", 50)
    running, worst, lock = [0], [0], threading.Lock()
    real = auth_service.verify_password

    def tracked(*args):
        with lock:
            running[0] += 1
            worst[0] = max(worst[0], running[0])
        try:
            time.sleep(0.02)
            return real(*args)
        finally:
            with lock:
                running[0] -= 1

    monkeypatch.setattr(auth_service, "verify_password", tracked)
    with ThreadPoolExecutor(4) as pool:
        codes = list(pool.map(lambda _: client.post("/v1/auth/login", json={"username": name, "password": throwaway.wrong()})
                              .status_code, range(4)))
    assert codes == [401] * 4
    assert worst[0] == 1                                    # unknown names used to run side by side


# ── one JSON document, several writers ──────────────────────────────────
def test_a_settings_change_does_not_undo_a_line_binding(client, platform):
    group = "C0000" + uuid.uuid4().hex[:28]
    with SessionLocal() as stale, SessionLocal() as other:
        # this session read the platform before the group was bound …
        row = stale.get(Platform, uuid.UUID(platform["id"]))
        assert "line_group_id" not in row.configuration
        stale.commit()
        row = stale.get(Platform, uuid.UUID(platform["id"]))
        _ = row.configuration
        line_service.bind_group(other, other.get(Platform, uuid.UUID(platform["id"])), group, actor="test")
        # … and writes its change afterwards
        platform_service.update_configuration(stale, row, configuration={"note": "kept"})
    with SessionLocal() as db:
        cfg = db.get(Platform, uuid.UUID(platform["id"])).configuration
        assert cfg["line_group_id"] == group and cfg["note"] == "kept"
        line_service.unbind(db, db.get(Platform, uuid.UUID(platform["id"])), actor="test")


def test_a_report_being_stored_protects_its_platform_from_housekeeping(client, monkeypatch):
    monkeypatch.setattr(settings, "DEMO_MODE", True)
    monkeypatch.setattr(settings, "DEMO_KEEP_GENERATED", 0)
    target = _new_platform(client)
    with SessionLocal() as citizen:
        citizen.add(Report(platform_id=uuid.UUID(target["id"]), category="flooding", severity="low", triage_severity="low",
                           reporter_role="citizen", status="received", source="web", raw_payload={}))
        citizen.flush()                                      # inserted, not committed: invisible to everybody else
        with SessionLocal() as db:
            removed = platform_service.prune_generated(db, keep=0)
        assert target["slug"] not in removed
        citizen.commit()
    with SessionLocal() as db:
        assert db.get(Platform, uuid.UUID(target["id"])) is not None
        assert target["slug"] not in platform_service.prune_generated(db, keep=0)
        db.delete(db.get(Platform, uuid.UUID(target["id"])))
        db.commit()


def test_replacing_demo_data_waits_for_a_report_being_stored(client):
    target = _new_platform(client)
    outcome = []

    def replace():
        with SessionLocal() as db:
            try:
                demo_seed_service.seed_into_platform(db, db.get(Platform, uuid.UUID(target["id"])), replace=True)
                outcome.append("replaced")
            except demo_seed_service.DemoDataConflictError:
                db.rollback()
                outcome.append("refused")

    with SessionLocal() as citizen:
        citizen.add(Report(platform_id=uuid.UUID(target["id"]), category="flooding", severity="low", triage_severity="low",
                           reporter_role="citizen", status="received", source="web", raw_payload={}))
        citizen.flush()
        worker = threading.Thread(target=replace)
        worker.start()
        time.sleep(0.4)
        assert outcome == []                                 # waiting for the report
        citizen.commit()
        worker.join(20)
    assert outcome == ["refused"]
    assert _db_says("SELECT count(*) FROM reports WHERE platform_id = :p", p=target["id"]) == 1


# ── LINE ────────────────────────────────────────────────────────────────
def test_line_is_not_asked_while_the_platform_row_is_locked(client, platform, monkeypatch):
    user = "U0000" + uuid.uuid4().hex[:28]
    seen = []

    def display_name(_user_id):
        # somebody else can take the row at this very moment
        with SessionLocal() as other:
            got = other.execute(text("SELECT 1 FROM platforms WHERE id = :p FOR UPDATE SKIP LOCKED"), {"p": platform["id"]}).scalar()
        seen.append((got, engine.pool.checkedout()))
        return "測試人員"

    monkeypatch.setattr(line, "display_name", display_name)
    with SessionLocal() as db:
        row = db.get(Platform, uuid.UUID(platform["id"]))
        assert line_service.bind_user(db, row, user, actor="test") is True
        assert line_service.bind_user(db, row, user, actor="test") is True   # already there: LINE is not asked again
        assert len(seen) == 1 and seen[0][0] == 1
        # a full list and an unknown person leave no lock behind either
        monkeypatch.setattr(line_service, "MAX_USERS", 1)
        assert line_service.bind_user(db, row, "U0000" + uuid.uuid4().hex[:28], actor="test") is False
        assert line_service.unbind_user(db, row, "nobody", actor="test") is False
        with SessionLocal() as other:
            assert other.execute(text("SELECT 1 FROM platforms WHERE id = :p FOR UPDATE SKIP LOCKED"), {"p": platform["id"]}).scalar() == 1
        assert line_service.unbind_user(db, row, user, actor="test") is True


def test_line_settings_lock_does_not_hold_up_a_citizens_report(client, platform):
    with SessionLocal() as db:
        line_service._lock_platform(db, db.get(Platform, uuid.UUID(platform["id"])))
        with SessionLocal() as citizen:
            citizen.execute(text("SET LOCAL lock_timeout = '2s'"))
            citizen.add(Report(platform_id=uuid.UUID(platform["id"]), category="flooding", severity="low",
                               triage_severity="low", reporter_role="citizen", status="received", source="web", raw_payload={}))
            citizen.commit()
        db.rollback()


# ── EMIC filing in flight ───────────────────────────────────────────────
def test_no_status_change_while_a_review_is_being_filed(client, platform):
    case_id = _case(client, platform["slug"])
    with case_service.review_guard(uuid.UUID(case_id)):
        for path, body in (("transition", {"status": "community_open"}), ("transition", {"status": "dismissed"}),
                           ("reopen", {"reason": "重新判斷"}), ("emic", {"emic_status": "處理中"}),
                           ("review", {"decision": "dismiss"})):
            resp = client.post(f"/v1/cases/{case_id}/{path}", json=body)
            assert resp.status_code == 409 and "正在審核" in resp.json()["detail"], (path, resp.text)
    assert client.get(f"/v1/cases/{case_id}").json()["case"]["status"] == "pending_review"
    assert client.post(f"/v1/cases/{case_id}/transition", json={"status": "community_open"}).status_code == 200


def test_an_accepted_emic_filing_is_never_lost_silently(client, platform, monkeypatch):
    case_id = _case(client, platform["slug"])

    def submit(db, platform_row, case, **_):
        # another API instance decides the case while EMIC is answering
        with SessionLocal() as other:
            row = other.get(IncidentCase, case.id)
            row.status = "dismissed"
            other.commit()
        return {"case_no": "EMIC-ORPHAN-1", "status": "已受理"}

    monkeypatch.setattr(case_service, "submit_to_emic", submit)
    resp = client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic"})
    assert resp.status_code == 409 and "EMIC-ORPHAN-1" in resp.json()["detail"] and "撤回" in resp.json()["detail"]
    events = client.get(f"/v1/cases/{case_id}").json()["events"]
    note = next(e for e in events if e["event_type"] == "emic_submission_orphaned")
    assert "EMIC-ORPHAN-1" in note["note"] and note["public"] is False
    with SessionLocal() as db:
        ev = db.scalar(select(EventOutbox).where(EventOutbox.event_type == "case.emic_submission_orphaned",
                                                 EventOutbox.aggregate_id == uuid.UUID(case_id)))
        assert ev.payload["emic_case_no"] == "EMIC-ORPHAN-1"
    public = client.get(f"/v1/public/platforms/{platform['slug']}/cases").text
    assert "EMIC-ORPHAN-1" not in public


def test_review_guard_still_refuses_a_second_review():
    key = uuid.uuid4()
    with case_service.review_guard(key):
        with pytest.raises(CaseActionError):
            with case_service.review_guard(key):
                pass


# ── maintenance command inside the image ────────────────────────────────
def test_unlock_command_ships_with_the_api(client, monkeypatch, capsys):
    from app.cli import unlock_user

    name = f"test-lock-{uuid.uuid4().hex[:8]}"
    with SessionLocal() as db:
        db.add(User(username=name, display_name="x", role="officer", password_hash=auth_service.hash_password(throwaway.strong()),
                    locked_until=auth_service._now() + auth_service.timedelta(minutes=10), failed_attempts=3))
        db.commit()
    monkeypatch.setattr(sys, "argv", ["unlock_user", "--list"])
    assert unlock_user.main() == 0 and name in capsys.readouterr().out
    monkeypatch.setattr(sys, "argv", ["unlock_user", name])
    assert unlock_user.main() == 0
    assert _db_says("SELECT locked_until FROM users WHERE username = :n", n=name) is None
    assert _db_says("SELECT count(*) FROM event_outbox WHERE event_type = 'user.unlocked' AND payload->>'username' = :n", n=name) == 1
