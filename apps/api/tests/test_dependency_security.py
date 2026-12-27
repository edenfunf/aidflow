"""Regression tests for the dependency and image hardening.

They pin down what the dependency versions guarantee, so a later downgrade or a
loosened pin fails here:

* form parsing limits (Starlette, python-multipart) on the unauthenticated
  upload endpoints;
* exact, advisory-free versions in requirements.txt and in the environment;
* contact details encrypted by the previous ``cryptography`` release still
  decrypt (existing rows must stay readable);
* JPEG / PNG / WebP uploads survive the Pillow major-version jump;
* the image itself: pinned base, no build tools, a HEALTHCHECK that works and
  no ``Server`` banner.
"""
from __future__ import annotations

import base64
import http.server
import io
import json
import re
import string
import threading
import time
import uuid
from importlib.metadata import version
from pathlib import Path

import pytest
from PIL import Image

from app.core.config import settings
from app.db import crypto

API_DIR = Path(__file__).resolve().parent.parent

# lowest release of each package without a published advisory
SECURITY_FLOORS = {
    "starlette": (1, 11, 2),
    "python-multipart": (0, 0, 36),
    "pillow": (13, 0, 0),
    "cryptography": (50, 0, 0),
    "pydantic-settings": (2, 14, 2),
    "psycopg-binary": (3, 3, 9),
    "sqlalchemy": (2, 0, 59),
    "pydantic": (2, 14, 2),
}


def _as_tuple(ver: str) -> tuple[int, ...]:
    return tuple(int(part) for part in re.findall(r"\d+", ver)[:3])


def _requirement_lines(name: str) -> list[str]:
    path = API_DIR / name
    if not path.exists():  # requirements-dev.txt is not copied into the image
        return []
    lines = (line.split("#", 1)[0].strip() for line in path.read_text(encoding="utf-8").splitlines())
    return [line for line in lines if line and not line.startswith("-")]


# ── dependency pins ────────────────────────────────────────────────────


def test_every_direct_dependency_is_pinned_to_an_exact_version():
    lines = _requirement_lines("requirements.txt")
    assert lines, "requirements.txt not found next to the application"
    for line in lines + _requirement_lines("requirements-dev.txt"):
        assert re.fullmatch(r"[A-Za-z0-9._-]+(\[[a-z,]+\])?==\d+(\.\d+)*", line), f"not an exact pin: {line!r}"


def test_requirements_do_not_pin_below_the_security_floor():
    pins = {}
    for line in _requirement_lines("requirements.txt"):
        name, _, ver = line.partition("==")
        pins[re.sub(r"\[.*\]", "", name).lower()] = _as_tuple(ver)
    pins["psycopg-binary"] = pins.get("psycopg", (0,))
    for name, floor in SECURITY_FLOORS.items():
        assert pins.get(name, (0,)) >= floor, f"{name} is pinned below {floor}"


def test_installed_packages_are_at_or_above_the_security_floor():
    for name, floor in SECURITY_FLOORS.items():
        assert _as_tuple(version(name)) >= floor, f"{name} {version(name)} is below {floor}"


def test_the_lock_file_matches_the_direct_pins_and_carries_hashes():
    """The image installs requirements.lock with --require-hashes: a version or
    a file that differs from what was tested is refused."""
    text = (API_DIR / "requirements.lock").read_text(encoding="utf-8")
    locked = dict(re.findall(r"^([a-z0-9._-]+)(?:\[[a-z,]+\])?==(\S+)", text, flags=re.M))
    for line in _requirement_lines("requirements.txt"):
        name, _, ver = line.partition("==")
        name = re.sub(r"\[.*\]", "", name).lower()
        assert locked.get(name) == ver, f"requirements.lock is out of date for {name}: regenerate it"
    assert len(locked) > len(_requirement_lines("requirements.txt")), "indirect dependencies are missing"
    for entry in re.split(r"\n(?=[a-z0-9])", text.strip()):
        assert "--hash=sha256:" in entry, f"no hash: {entry.splitlines()[0]}"
    if (API_DIR / "Dockerfile").exists():
        assert "--require-hashes" in _dockerfile() and "-r requirements.lock" in _dockerfile()


# ── form parsing limits on the anonymous upload endpoint ───────────────


def _photo_target() -> tuple[str, dict]:
    """An upload URL plus the matching upload token. Without the token the
    request guard answers 404 before the body is parsed at all; these tests
    are about the parser, so they hold a valid one (for a report id that does
    not exist, which is all the parser stage needs)."""
    from app.services import report_service

    report_id = uuid.uuid4()
    return f"/v1/public/reports/{report_id}/photos", {"X-Upload-Token": report_service.upload_token(report_id)}


def test_urlencoded_body_with_too_many_fields_is_cut_off(client):
    # Starlette < 1.3.1 ignored max_fields for urlencoded bodies: 200,000
    # fields were parsed on the event loop before any handler or limiter ran
    body = "&".join(f"f{i}=1" for i in range(1001))
    url, token = _photo_target()
    resp = client.post(url, content=body, headers={"content-type": "application/x-www-form-urlencoded", **token})
    assert resp.status_code == 400, resp.text
    assert "Too many fields" in resp.json()["detail"]


def test_multipart_body_with_too_many_fields_is_cut_off(client):
    url, token = _photo_target()
    resp = client.post(url, data={f"f{i}": "1" for i in range(1001)},
                       files={"file": ("a.png", io.BytesIO(b"x"), "image/png")}, headers=token)
    assert resp.status_code == 400, resp.text
    assert "Too many fields" in resp.json()["detail"]


def test_semicolon_separated_body_is_not_parsed_quadratically(client):
    # python-multipart < 0.0.30 took seconds for a few hundred KB of "a;a;a;…"
    # (about 2 s for 585 KB, milliseconds in the pinned release)
    body = "a;" * 300_000
    url, token = _photo_target()
    started = time.perf_counter()
    resp = client.post(url, content=body, headers={"content-type": "application/x-www-form-urlencoded", **token})
    elapsed = time.perf_counter() - started
    assert resp.status_code in (400, 422), resp.text
    assert elapsed < 1.0, f"form parsing took {elapsed:.2f}s"


def test_client_chosen_charset_does_not_reach_a_slow_codec(client):
    # Starlette < 1.11.0 decoded form fields with whatever codec the client
    # named; "punycode" is quadratic (1.3 s for 100 KB, minutes for 1 MB)
    # and blocked every other request. No login or token is needed here.
    url = f"/v1/public/platforms/none/cases/{uuid.uuid4()}/community-report"
    body = b'--b\r\nContent-Disposition: form-data; name="note"\r\n\r\n' + b"9" * 200_000 + b"\r\n--b--\r\n"
    started = time.perf_counter()
    resp = client.post(url, content=body, headers={"content-type": "multipart/form-data; boundary=b; charset=punycode"})
    elapsed = time.perf_counter() - started
    assert resp.status_code == 422, resp.text
    assert elapsed < 1.0, f"form parsing took {elapsed:.2f}s"


def test_a_path_with_a_trailing_newline_matches_no_route(client):
    # Starlette < 1.11.1 routed /x%0A to /x, past any exact-path rule in front
    assert client.get("/v1/public/platforms").status_code == 200
    assert client.get("/v1/public/platforms%0A").status_code == 404


# ── stored personal data stays readable across the cryptography upgrade ─

# Both values were produced by cryptography 45.0.7 (bundled OpenSSL 3.5.2) with
# a fixed nonce: values written by an older release must stay readable.
PLAINTEXT = "0912-345-678 王小明 test@example.org"
STORED_BY_45_B64_KEY = (
    "enc:v1:ZGVmZ2hpamtsbW5veCLvVFTaYqsTVGjQ-oLkdqdyiewT4tMGwqLYCJ7bxCXkhSXuI2D8uxeXTmNnnyFVxR7Lq7xqmg=="
)
STORED_BY_45_STRING_KEY = (
    "enc:v1:ZGVmZ2hpamtsbW5vID8N4NGl_HdUZOHf7jEprxlJJP8L7D0O_PPgIZMESQUYEvPTAwroV3cj7mEeUzcHaL4nNVWOMw=="
)


def test_values_encrypted_by_the_previous_cryptography_release_still_decrypt(monkeypatch):
    # a 32-byte key supplied as URL-safe base64 (test pattern 00 01 02 … 1f)
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEY", base64.urlsafe_b64encode(bytes(range(32))).decode())
    assert crypto.decrypt(STORED_BY_45_B64_KEY) == PLAINTEXT
    # any other string is hashed to 32 bytes
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEY", string.digits * 4)
    assert crypto.decrypt(STORED_BY_45_STRING_KEY) == PLAINTEXT
    # and what is written today reads back, while a wrong key never yields plaintext
    again = crypto.encrypt(PLAINTEXT)
    assert again != PLAINTEXT and crypto.decrypt(again) == PLAINTEXT
    monkeypatch.setattr(settings, "DATA_ENCRYPTION_KEY", string.ascii_lowercase * 2)
    assert crypto.decrypt(STORED_BY_45_STRING_KEY) == crypto.UNREADABLE


# ── photo uploads across the Pillow 11 → 13 jump ───────────────────────


def _encoded(fmt: str) -> bytes:
    buf = io.BytesIO()
    if fmt == "JPEG":
        # a phone-sized landscape frame, stored rotated, with maker and GPS tags
        img = Image.new("RGB", (3000, 1500), (180, 40, 40))
        exif = Image.Exif()
        exif[0x0112] = 6  # Orientation: rotate 90° clockwise to display
        exif[0x010F] = "PhoneMaker"
        exif[0x8825] = {1: "N", 2: (24.0, 1.0, 25.0), 3: "E", 4: (121.0, 9.0, 26.0)}
        img.save(buf, format="JPEG", exif=exif)
    elif fmt == "PNG":
        Image.new("P", (64, 48), 3).save(buf, format="PNG")
    else:
        Image.new("RGBA", (64, 48), (20, 120, 200, 128)).save(buf, format="WEBP", quality=80)
    return buf.getvalue()


@pytest.mark.parametrize(
    ("fmt", "ctype", "name", "expected_size"),
    [
        ("JPEG", "image/jpeg", "phone.jpg", (1280, 2560)),  # upright and downscaled to the 2560 px edge
        ("PNG", "image/png", "shot.png", (64, 48)),
        ("WEBP", "image/webp", "shot.webp", (64, 48)),
    ],
)
def test_jpeg_png_and_webp_uploads_are_reencoded_and_served(client, platform, fmt, ctype, name, expected_size):
    created = client.post(
        f"/v1/public/platforms/{platform['slug']}/reports",
        json={"category": "flooding", "description": "積水", "reporter_role": "citizen",
              "address": "南投縣仁愛鄉台14甲線 18K 旁 12 號", "lat": 23.9712, "lon": 120.9612,
              "client_key": f"dep-{fmt}-{uuid.uuid4().hex[:6]}"},
    )
    assert created.status_code == 201, created.text
    raw = _encoded(fmt)
    resp = client.post(f"/v1/public/reports/{created.json()['report_id']}/photos",
                       files={"file": (name, io.BytesIO(raw), ctype)},
                       headers={"X-Upload-Token": created.json()["upload_token"]})
    assert resp.status_code == 201, resp.text
    assert resp.json()["content_type"] == ctype
    served = client.get(resp.json()["url"])
    assert served.status_code == 200 and served.headers["content-type"] == ctype
    assert b"PhoneMaker" not in served.content
    with Image.open(io.BytesIO(served.content)) as out:
        out.load()
        assert out.format == fmt and out.size == expected_size
        assert not out.getexif()


# ── the API image ──────────────────────────────────────────────────────


def _dockerfile() -> str:
    path = API_DIR / "Dockerfile"
    if not path.exists():
        pytest.skip("Dockerfile is not next to the application")
    return path.read_text(encoding="utf-8")


def test_dockerfile_pins_the_base_image_and_drops_build_tools():
    text = _dockerfile()
    froms = re.findall(r"^FROM\s+(\S+)", text, flags=re.M)
    assert froms
    for ref in froms:
        # exact patch release + distribution, and the index digest
        assert re.fullmatch(r"python:\d+\.\d+\.\d+-slim-[a-z]+@sha256:[0-9a-f]{64}", ref), ref
    assert re.search(r"apt-get[^\n]*\bupgrade\b", text), "Debian security updates are not applied"
    assert "pip uninstall -y setuptools wheel" in text and "-m pip uninstall -y pip" in text
    assert re.search(r"^USER\s+(?!root\b)\S+", text, flags=re.M), "the image must not run as root"


def test_dockerfile_starts_uvicorn_without_the_server_banner():
    text = _dockerfile()
    cmd = re.findall(r"^CMD\s+(.+)$", text, flags=re.M)
    assert cmd and "uvicorn" in cmd[-1] and "--no-server-header" in cmd[-1]
    # and for any other start command run in this image (platform override)
    assert re.search(r"^\s*UVICORN_SERVER_HEADER=false\b", text, flags=re.M)


class _Health(http.server.BaseHTTPRequestHandler):
    def do_GET(self):  # noqa: N802 — http.server naming
        ok = self.path == "/v1/health" and self.server.healthy
        self.send_response(200 if ok else 503)
        self.end_headers()

    def log_message(self, *args):  # keep the test output quiet
        pass


def test_dockerfile_healthcheck_runs_the_probe_script():
    # exec form, no shell quoting: the command first proposed for this image
    # did not compile on Python 3.11 and would have left it "unhealthy" forever
    match = re.search(r"^HEALTHCHECK\b[^\n]*\\\n\s*CMD\s+(\[.+\])\s*$", _dockerfile(), flags=re.M)
    assert match, "no exec-form HEALTHCHECK in the Dockerfile"
    assert json.loads(match.group(1)) == ["python", "/app/healthcheck.py"]
    assert (API_DIR / "healthcheck.py").exists()


def test_health_probe_reports_healthy_unhealthy_and_down():
    import healthcheck

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), _Health)
    server.healthy = True
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        assert healthcheck.healthy(port) is True
        server.healthy = False
        assert healthcheck.healthy(port) is False
    finally:
        server.shutdown()
        server.server_close()
        thread.join(timeout=5)
    # nothing listening any more → unhealthy, not an exception or a hang
    assert healthcheck.healthy(port, timeout=2) is False
