"""Break-glass account unlock, from a checkout of this repository.

The command itself ships with the API (apps/api/app/cli/unlock_user.py); on a
deployed service run it in the API container instead:

    python -m app.cli.unlock_user officer1
    python -m app.cli.unlock_user --list

From a checkout it needs the API's Python dependencies installed and
DATABASE_URL in the environment (the same value the API uses):

    python scripts/unlock_user.py officer1
"""
from __future__ import annotations

import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1] / "apps" / "api"))

from app.cli.unlock_user import main  # noqa: E402

if __name__ == "__main__":
    raise SystemExit(main())
