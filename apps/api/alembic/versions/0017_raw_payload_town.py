"""``reports.raw_payload`` no longer keeps the township as it was typed.

The form field accepts up to 50 characters and only a township of the
platform's county is stored in ``reports.town``; the raw copy could hold
anything a person typed there. New rows do not contain the key any more; it is
removed from the rows already written. Nothing reads it.

Additive and safe on existing data; downgrade is a no-op.

Revision ID: 0017_raw_payload_town
Revises: 0016_auth_idle_payload_cleanup
"""
from __future__ import annotations

from typing import Sequence, Union

from alembic import op

revision: str = "0017_raw_payload_town"
down_revision: Union[str, None] = "0016_auth_idle_payload_cleanup"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.execute("UPDATE reports SET raw_payload = raw_payload - 'town' WHERE jsonb_exists(raw_payload, 'town')")


def downgrade() -> None:
    # the removed copies are not restored (nothing reads them)
    op.execute("SELECT 1")
