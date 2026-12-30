"""Build reproducible source-only distributions without repository history."""
from __future__ import annotations

import argparse
import hashlib
import subprocess
from pathlib import Path, PurePosixPath
from zipfile import ZIP_DEFLATED, ZipFile, ZipInfo, is_zipfile

ROOT = Path(__file__).resolve().parents[1]
BUNDLED_MAPS = {
    f"apps/api/app/data/ardswc/ardswc-{layer}.zip"
    for layer in ("impact", "landslide", "streams")
}
COMMON = {
    "LICENSE", "SECURITY.md", "SECURITY_AND_LIMITATIONS.md", ".gitignore", ".gitattributes",
    ".gitleaks.toml", "openapi/openapi.json", "openapi/README.md",
    "scripts/check_contract.py", "scripts/validate_schemas.py", "scripts/unlock_user.py",
    "client/export_openapi.sh", "client/seed_demo.sh",
}
FULL = {
    ".env.example", "README.md", "DEPLOY_ZEABUR.md", "Makefile", "docker-compose.yml",
    "docker-compose.prod.yml", "docker-compose.override.example.yml", "docs/architecture.md",
    "docs/INSTALL.md", "docs/RELEASE.md", ".github/dependabot.yml", ".github/workflows/ci.yml",
    "scripts/export_source.py", "scripts/api_tests.sh", "scripts/preflight.sh", "scripts/wait_for_api.sh",
    "deploy/Caddyfile", "deploy/Caddyfile.single-domain", "deploy/nginx.conf.example",
    "deploy/nginx.single-domain.conf.example",
}
API = {
    "main.py", "healthcheck.py", "Dockerfile", ".dockerignore", "bandit.yaml",
    "requirements.txt", "requirements.lock", "requirements-dev.txt", "alembic.ini", "alembic/script.py.mako",
    "scripts/.gitignore", "README.md",
}
WEB = {
    "Dockerfile", ".dockerignore", "next-env.d.ts", "next.config.js", "package.json",
    "package-lock.json", "postcss.config.js", "security-headers.cjs", "tailwind.config.ts",
    "tsconfig.json", "public/robots.txt", "app/icon.svg",
}


def allowed(name: str, backend: bool) -> bool:
    path = PurePosixPath(name)
    if path.is_absolute() or ".." in path.parts or "\\" in name or ":" in name:
        return False
    if name in COMMON or (path.parent.as_posix() in {"samples", "schemas"} and path.suffix == ".json"):
        return True
    if name.startswith("apps/api/"):
        sub = name.removeprefix("apps/api/")
        return sub in API or sub.startswith("app/data/") or (sub.startswith(("app/", "alembic/", "tests/", "scripts/")) and path.suffix == ".py")
    if backend:
        return False
    if name.startswith("apps/web/"):
        sub = name.removeprefix("apps/web/")
        return sub in WEB or (sub.startswith(("app/", "components/", "lib/", "scripts/", "tests/"))
                              and path.suffix in {".ts", ".tsx", ".css", ".cjs", ".mjs"})
    return name in FULL


def source(name: str) -> bytes:
    path = ROOT / name
    if path.resolve() != path or not path.is_file() or path.stat().st_size > 4_000_000:
        raise ValueError(f"Not a regular source file: {name}")
    # Preserve the three bundled map archives byte for byte. All other
    # release files still have to pass the UTF-8 source checks below.
    if name in BUNDLED_MAPS:
        if not is_zipfile(path):
            raise ValueError(f"Invalid bundled map: {name}")
        return path.read_bytes()
    data = path.read_text(encoding="utf-8")
    if "\0" in data:
        raise ValueError(f"Binary content: {name}")
    return data.encode("utf-8")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("destination", type=Path)
    parser.add_argument("--include", action="append", default=[], help="One reviewed, untracked source path")
    args = parser.parse_args()
    if not (ROOT / ".git").exists():
        raise SystemExit("Run from a Git checkout.")
    tracked = subprocess.check_output(["git", "ls-files", "-z", "--cached"], cwd=ROOT)
    names = set(tracked.decode("utf-8").strip("\0").split("\0"))
    for name in args.include:
        if not allowed(name, False):
            raise SystemExit(f"Not an allowed source path: {name}")
        names.add(name)
    files = {n: source(n) for n in names if allowed(n, False)}
    missing = (FULL | COMMON | BUNDLED_MAPS | {"apps/api/README.md", "apps/api/main.py", "apps/web/package-lock.json"}) - files.keys()
    if missing:
        raise SystemExit(f"Missing release files: {sorted(missing)}")
    args.destination.mkdir(parents=True, exist_ok=True)
    checksums = []
    for backend, filename in [(False, "aidflow-source.zip"), (True, "aidflow-api-source.zip")]:
        entries = {n: data for n, data in files.items() if allowed(n, backend)}
        if backend:
            entries["README.md"] = entries["apps/api/README.md"]
        archive = args.destination / filename
        with ZipFile(archive, "w", compression=ZIP_DEFLATED) as z:
            for name, data in sorted(entries.items()):
                info = ZipInfo(name)
                info.create_system = 3
                info.external_attr = (0o100755 if name.endswith(".sh") else 0o100644) << 16
                z.writestr(info, data, compress_type=ZIP_DEFLATED)
        with ZipFile(archive) as z:
            if z.testzip() is not None:
                raise ValueError(f"Archive validation failed: {filename}")
        checksums.append(f"{hashlib.sha256(archive.read_bytes()).hexdigest()}  {filename}\n")
        print(f"{filename}: {len(entries)} files")
    (args.destination / "SHA256SUMS").write_text("".join(checksums), encoding="utf-8", newline="\n")


if __name__ == "__main__":
    main()
