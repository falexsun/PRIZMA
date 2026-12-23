from datetime import datetime

from sqlalchemy import Boolean, Column, DateTime, ForeignKey, Integer, String, Table, UniqueConstraint, func
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


monitoring_group_sources = Table(
    "monitoring_group_sources", Base.metadata,
    Column("group_id", ForeignKey("monitoring_groups.id", ondelete="CASCADE"), primary_key=True),
    Column("subscription_id", ForeignKey("subscriptions.id", ondelete="CASCADE"), primary_key=True, index=True),
)


class MonitoringGroup(Base):
    __tablename__ = "monitoring_groups"
    __table_args__ = (UniqueConstraint("user_id", "name", name="uq_monitoring_group_owner_name"),)

    id: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[int] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    name: Mapped[str] = mapped_column(String(255))
    is_municipality: Mapped[bool] = mapped_column(Boolean, default=True)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), server_default=func.now())
