"""client/seed_demo.sh: the administrator's password and the session token are
kept off every command line, and never travel over clear text.

Needs bash and curl and the repository checkout, so it is skipped inside the
runtime image. It imports nothing of the application; on a developer machine:

    cd apps/api && python -m pytest --noconftest tests/test_seed_script.py
"""
from __future__ import annotations

import json
import os
import shutil
# runs the repository's own seed script with fixed arguments, no shell string
import subprocess  # nosec B404
import threading
import uuid
from http.server import BaseHTTPRequestHandler, HTTPServer
from pathlib import Path

import pytest

from tests import throwaway


class _SeedApi(BaseHTTPRequestHandler):
    seen: list[dict] = []
    token = str()  # set per test run
    must_change = False

    def do_POST(self):  # noqa: N802 — http.server's naming
        body = self.rfile.read(int(self.headers.get("Content-Length") or 0))
        _SeedApi.seen.append({"path": self.path, "body": body, "auth": self.headers.get("Authorization")})
        if self.path == "/v1/auth/login":
            answer = {"token": _SeedApi.token, "user": {"must_change_password": _SeedApi.must_change}}
        else:
            answer = {"seeded": True, "slug": "nantou-heavy-rain-demo", "platform_id": str(uuid.uuid4())}
        self._json(answer)

    def do_GET(self):  # noqa: N802
        self._json({"status": "ok"})

    def _json(self, payload: dict):
        data = json.dumps(payload).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(data)))
        self.end_headers()
        self.wfile.write(data)

    def log_message(self, *args):  # keep the test output quiet
        return


def _seed_script() -> Path:
    parents = Path(__file__).resolve().parents
    script = parents[3] / "client" / "seed_demo.sh" if len(parents) > 3 else None
    bash, curl = shutil.which("bash"), shutil.which("curl")
    if script is None or not script.is_file() or not bash or not curl:
        pytest.skip("client/seed_demo.sh, bash or curl is not available in this environment")
    return script


def test_seed_script_keeps_the_password_and_token_off_every_command_line(tmp_path):
    script = _seed_script()
    real_curl = shutil.which("curl")
    argv_log = tmp_path / "curl-argv.log"
    shim_dir = tmp_path / "bin"
    shim_dir.mkdir()
    shim = shim_dir / "curl"
    shim.write_text(f'#!/bin/sh\nprintf "%s\\n" "$*" >> "{argv_log.as_posix()}"\nexec "{Path(real_curl).as_posix()}" "$@"\n', newline="\n")
    shim.chmod(0o755)

    # quotes, a back-slash and a dollar sign: what broke the hand-written JSON before
    secret = 'p"w\\d $HOME ' + throwaway.strong()
    _SeedApi.seen, _SeedApi.token = [], "tok." + throwaway.opaque("session")
    server = HTTPServer(("127.0.0.1", 0), _SeedApi)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        env = {"PATH": f"{shim_dir}{os.pathsep}{os.environ['PATH']}", "HOME": str(tmp_path), "TMPDIR": tmp_path.as_posix(),
               **{k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}, "ADMIN_USERNAME": "admin",
               "ADMIN_PASSWORD": secret, "API_BASE_URL": f"http://127.0.0.1:{server.server_port}", "FORCE": "1"}
        if os.name == "nt":
            # Git Bash prepends its bundled curl ahead of the inherited PATH.
            init = tmp_path / "bash-env"
            init.write_text('export PATH="$(cygpath -u "$SHIM_DIR"):$PATH"\n', newline="\n")
            env.update(BASH_ENV=init.as_posix(), SHIM_DIR=shim_dir.as_posix())
        done = subprocess.run([shutil.which("bash"), str(script)], env=env, capture_output=True, text=True,  # nosec B603
                              timeout=60)
    finally:
        server.shutdown()
        server.server_close()
    assert done.returncode == 0, done.stderr
    login = next(r for r in _SeedApi.seen if r["path"] == "/v1/auth/login")
    assert json.loads(login["body"]) == {"username": "admin", "password": secret}  # arrives intact, properly escaped
    seed = next(r for r in _SeedApi.seen if r["path"].startswith("/v1/demo/nantou"))
    assert seed["path"].endswith("?force=true") and seed["auth"] == f"Bearer {_SeedApi.token}"
    argv = argv_log.read_text()
    assert argv.count("\n") >= 3
    assert secret not in argv and "p\"w" not in argv and _SeedApi.token not in argv
    assert secret not in done.stdout + done.stderr and _SeedApi.token not in done.stdout + done.stderr
    assert not list(tmp_path.glob("**/auth-header"))  # the header file is removed on exit


@pytest.mark.parametrize("url", ["http://api.example.org", "http://10.0.0.5:8000", "ftp://localhost/x",
                                 "http://localhost.evil.example.net", "http://127.0.0.1.evil.example.net:8000",
                                 "http://localhost:80@evil.example.net", "http://localhost/@evil.example.net",
                                 "https://user@api.example.org"])
def test_seed_script_refuses_a_clear_text_api_address(tmp_path, url):
    script = _seed_script()
    env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "TMPDIR": tmp_path.as_posix(),
               **{k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}, "ADMIN_USERNAME": "admin",
           "ADMIN_PASSWORD": throwaway.strong(), "API_BASE_URL": url}
    done = subprocess.run([shutil.which("bash"), str(script)], env=env, capture_output=True, text=True,  # nosec B603
                          timeout=30)
    assert done.returncode == 1 and "https://" in done.stderr and "Health check" not in done.stdout


def test_seed_script_says_when_the_account_must_change_its_password(tmp_path):
    script = _seed_script()
    _SeedApi.seen, _SeedApi.token, _SeedApi.must_change = [], throwaway.opaque("session"), True
    server = HTTPServer(("127.0.0.1", 0), _SeedApi)
    threading.Thread(target=server.serve_forever, daemon=True).start()
    try:
        env = {"PATH": os.environ["PATH"], "HOME": str(tmp_path), "TMPDIR": tmp_path.as_posix(),
               **{k: os.environ[k] for k in ("SYSTEMROOT", "WINDIR") if k in os.environ}, "ADMIN_USERNAME": "admin",
               "ADMIN_PASSWORD": throwaway.strong(), "API_BASE_URL": f"http://127.0.0.1:{server.server_port}"}
        done = subprocess.run([shutil.which("bash"), str(script)], env=env, capture_output=True, text=True,  # nosec B603
                              timeout=60)
    finally:
        _SeedApi.must_change = False
        server.shutdown()
        server.server_close()
    assert done.returncode == 1 and "change its password" in done.stderr
    assert [r["path"] for r in _SeedApi.seen] == ["/v1/auth/login"]
