"""Store passenger route requests for driver-side discovery.

Revision ID: 20261012_0005
Revises: 20261009_0004
"""

import geoalchemy2
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

from alembic import op

revision: str = "20261012_0005"
down_revision: str = "20261009_0004"
branch_labels: str | None = None
depends_on: str | None = None


def upgrade() -> None:
    op.create_table(
        "passenger_requests",
        sa.Column("id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("passenger_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column(
            "pickup",
            geoalchemy2.Geography(geometry_type="POINT", srid=4326, spatial_index=False),
            nullable=False,
        ),
        sa.Column(
            "dropoff",
            geoalchemy2.Geography(geometry_type="POINT", srid=4326, spatial_index=False),
            nullable=False,
        ),
        sa.Column("desired_departure_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("requested_seats", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(16), nullable=False),
        sa.Column(
            "created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False
        ),
        sa.CheckConstraint("requested_seats BETWEEN 1 AND 8", name="passenger_request_seats_1_8"),
        sa.CheckConstraint(
            "status IN ('active', 'cancelled')", name="passenger_request_status_valid"
        ),
        sa.ForeignKeyConstraint(["passenger_id"], ["users.id"], ondelete="RESTRICT"),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_passenger_requests_passenger_id", "passenger_requests", ["passenger_id"])
    op.create_index(
        "ix_passenger_requests_status_time",
        "passenger_requests",
        ["status", "desired_departure_at"],
    )
    op.create_index(
        "ix_passenger_requests_pickup_gist",
        "passenger_requests",
        ["pickup"],
        postgresql_using="gist",
    )
    op.create_index(
        "ix_passenger_requests_dropoff_gist",
        "passenger_requests",
        ["dropoff"],
        postgresql_using="gist",
    )


def downgrade() -> None:
    op.drop_table("passenger_requests")
