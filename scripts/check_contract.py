"""Check or regenerate the public API snapshot, without connecting to a database."""
import json
import os
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def main():
    sys.path.insert(0, str(ROOT / "apps/api"))
    os.environ.update(ENVIRONMENT="test", PUBLIC_DEPLOYMENT="false", DATABASE_URL="postgresql+psycopg://localhost/contract")
    from main import app

    schema = app.openapi()
    snapshot = ROOT / "openapi/openapi.json"
    fields = schema["components"]["schemas"]["ReportCreate"]["properties"]
    report = json.loads((ROOT / "schemas/report-create.schema.json").read_text(encoding="utf-8"))
    if fields.keys() != report["properties"].keys():
        raise SystemExit("ReportCreate field mismatch: " + str(fields.keys() ^ report["properties"].keys()))
    if sys.argv[1:] == ["--write"]:
        snapshot.write_text(json.dumps(schema, indent=2, ensure_ascii=False) + "\n", encoding="utf-8", newline="\n")
    if schema != json.loads(snapshot.read_text(encoding="utf-8")):
        raise SystemExit("OpenAPI drift. Review changes and run python scripts/check_contract.py --write")
    print(f"OpenAPI matches {len(schema['paths'])} paths and {len(fields)} report fields.")


if __name__ == "__main__":
    main()
