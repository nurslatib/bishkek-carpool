"""Enable the PostGIS extension.

Revision ID: 20261009_0001
Revises:
Create Date: 2026-10-09
"""

from alembic import op

revision: str = "20261009_0001"
down_revision: str | None = None
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.execute("CREATE EXTENSION IF NOT EXISTS postgis")


def downgrade() -> None:
    # The extension can be shared by data outside this application. Dropping it
    # automatically would be destructive, so downgrade intentionally keeps it.
    pass
