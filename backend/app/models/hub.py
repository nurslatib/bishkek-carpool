import uuid
from datetime import datetime
from enum import StrEnum

from geoalchemy2 import Geography
from sqlalchemy import Boolean, CheckConstraint, DateTime, String, func, true
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class HubKind(StrEnum):
    UNIVERSITY = "university"
    BUSINESS_CENTER = "business_center"


class Hub(Base):
    """A shared end of many rides: a university or business centre (ADR 0008).

    Rows are synchronised from ``app/data/hubs.json``; a hub dropped from the file
    is deactivated, not deleted, because trips and requests keep referring to it.
    """

    __tablename__ = "hubs"
    __table_args__ = (
        CheckConstraint("kind IN ('university', 'business_center')", name="hub_kind_valid"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True, default=uuid.uuid4)
    code: Mapped[str] = mapped_column(String(32), unique=True, nullable=False)
    name: Mapped[str] = mapped_column(String(160), nullable=False)
    short_name: Mapped[str] = mapped_column(String(60), nullable=False)
    kind: Mapped[str] = mapped_column(String(32), nullable=False)
    # Where cars stop: a point on a public street by the main entrance.
    location: Mapped[object] = mapped_column(
        Geography(geometry_type="POINT", srid=4326, spatial_index=False), nullable=False
    )
    is_active: Mapped[bool] = mapped_column(
        Boolean, default=True, server_default=true(), nullable=False
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), server_default=func.now(), nullable=False
    )
