"""Server-side idle timeout, raw payload clean-up, password-change flag.

1. ``users.last_seen_at`` — the time of the account's last console request,
   for the server-side idle timeout (AUTH_IDLE_MINUTES). Nullable; existing
   sessions simply start counting from their next request.
2. ``reports.raw_payload`` no longer keeps the device identifier (only its
   salted hash is meant to be stored, in ``reporter_key``) nor a second copy
   of the address. Both keys are removed from the rows already written.
3. ``users.must_change_password`` becomes binding on the server (it used to
   be honoured only by the web console, and only while
   AUTH_FORCE_PASSWORD_CHANGE was on). Where that setting is off, flags left
   on existing accounts had no effect until now; they are cleared so that
   nobody is suddenly sent to the change-password page by this upgrade.

4. ``notification_logs.detail`` of e-mail deliveries: an SMTP server's refusal
   used to be stored verbatim, recipient address included, next to the
   deliberately masked ``recipient`` column. Addresses in existing rows are
   replaced by the redaction marker (new rows never contain one).

Additive and safe on existing data. Downgrade drops the column; the removed
payload keys and cleared flags are not restored (nothing reads them).

Revision ID: 0016_auth_idle_payload_cleanup
Revises: 0015_encrypt_reporter_pii
"""
from __future__ import annotations

from typing import Sequence, Union

import sqlalchemy as sa
from alembic import op

from app.core.config import settings

revision: str = "0016_auth_idle_payload_cleanup"
down_revision: Union[str, None] = "0015_encrypt_reporter_pii"
branch_labels: Union[str, Sequence[str], None] = None
depends_on: Union[str, Sequence[str], None] = None


def upgrade() -> None:
    op.add_column("users", sa.Column("last_seen_at", sa.DateTime(timezone=True), nullable=True))
    op.execute(
        "UPDATE reports SET raw_payload = raw_payload - 'client_key' - 'address' "
        "WHERE jsonb_exists(raw_payload, 'client_key') OR jsonb_exists(raw_payload, 'address')"
    )
    if not settings.AUTH_FORCE_PASSWORD_CHANGE:
        op.execute("UPDATE users SET must_change_password = false WHERE must_change_password")
    op.execute(
        "UPDATE notification_logs "
        "SET detail = regexp_replace(detail, '[[:alnum:]._%+-]+@[[:alnum:]-]+(\\.[[:alnum:]-]+)+', '[已遮蔽]', 'g') "
        "WHERE channel = 'email' AND detail LIKE '%@%'"
    )


def downgrade() -> None:
    op.drop_column("users", "last_seen_at")
