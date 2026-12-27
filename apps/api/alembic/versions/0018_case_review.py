"""Trace merged cases and protect the helper contact for each submission."""
import sqlalchemy as sa
from alembic import op

revision = "0018_case_review"
down_revision = "0017_raw_payload_town"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("incident_cases", sa.Column("merged_into_id", sa.Uuid(), nullable=True))
    op.create_foreign_key("fk_case_merge", "incident_cases", "incident_cases",
                          ["merged_into_id"], ["id"], ondelete="SET NULL")
    op.create_index("ix_incident_cases_merged_into_id", "incident_cases", ["merged_into_id"])
    op.add_column("case_events", sa.Column("helper_name", sa.Text(), nullable=True))
    op.add_column("case_events", sa.Column("helper_contact", sa.Text(), nullable=True))


def downgrade() -> None:
    # Downgrading would orphan old progress links and discard encrypted contact data.
    if op.get_bind().scalar(sa.text(
        "SELECT EXISTS(SELECT 1 FROM incident_cases WHERE merged_into_id IS NOT NULL) "
        "OR EXISTS(SELECT 1 FROM case_events WHERE helper_contact IS NOT NULL)"
    )):
        raise RuntimeError("Back up and reconcile merged cases and helper submissions before downgrading.")
    op.drop_column("case_events", "helper_contact")
    op.drop_column("case_events", "helper_name")
    op.drop_index("ix_incident_cases_merged_into_id", table_name="incident_cases")
    op.drop_constraint("fk_case_merge", "incident_cases", type_="foreignkey")
    op.drop_column("incident_cases", "merged_into_id")
