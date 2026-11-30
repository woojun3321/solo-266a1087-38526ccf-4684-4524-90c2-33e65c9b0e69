"""ORM 模型：设备与检修记录。"""
import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    ForeignKey,
    Index,
    String,
    Text,
    UniqueConstraint,
    Uuid,
    func,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base

STATUS_ACTIVE = "active"
STATUS_REMOVED = "removed"


class Device(Base):
    __tablename__ = "devices"
    __table_args__ = (
        # 普通索引，加速按归一化序列号查重；重号清零后可再建唯一索引
        Index("ix_devices_serial_norm", "serial_norm"),
        Index("ix_devices_status", "status"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    # 登记时的原始序列号（保留大小写）
    serial: Mapped[str] = mapped_column(String(128), nullable=False)
    # 归一化序列号（大写），查重忽略大小写
    serial_norm: Mapped[str] = mapped_column(String(128), nullable=False)
    status: Mapped[str] = mapped_column(
        String(16), nullable=False, default=STATUS_ACTIVE
    )
    # 被归并移除时，记录保留方设备 ID
    merged_into_id: Mapped[uuid.UUID | None] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("devices.id", ondelete="SET NULL"),
        nullable=True,
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True),
        nullable=False,
        server_default=func.now(),
        onupdate=func.now(),
    )

    maintenances: Mapped[list["Maintenance"]] = relationship(
        back_populates="device", lazy="selectin"
    )


class Maintenance(Base):
    __tablename__ = "maintenances"
    __table_args__ = (
        Index("ix_maintenances_device_id", "device_id"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    device_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("devices.id", ondelete="RESTRICT"),
        nullable=False,
    )
    description: Mapped[str] = mapped_column(Text, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    device: Mapped[Device] = relationship(back_populates="maintenances")


class ReservationBatch(Base):
    """运维按到货单提交的一批序列号预留。

    预留以 expires_at 判定是否有效；过期后未登记的号自动释放。
    批号与预留记录都落库，因此服务重启后未到期预留继续有效。
    """

    __tablename__ = "reservation_batches"
    __table_args__ = (
        Index("ix_reservation_batches_expires_at", "expires_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    batch_no: Mapped[str] = mapped_column(String(64), nullable=False, unique=True)
    # 预留时长（秒），便于审计与展示
    reserved_seconds: Mapped[int] = mapped_column(nullable=False)
    reserved_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )
    expires_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False
    )

    reservations: Mapped[list["Reservation"]] = relationship(
        back_populates="batch", lazy="selectin"
    )


class Reservation(Base):
    """批内单个序列号的预留；已登记后登记接口会标记 consumed_at。"""

    __tablename__ = "reservations"
    __table_args__ = (
        UniqueConstraint(
            "batch_no", "serial_norm", name="uq_reservations_batch_serial"
        ),
        Index("ix_reservations_serial_norm", "serial_norm"),
        Index("ix_reservations_batch_no", "batch_no"),
    )

    id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4
    )
    batch_id: Mapped[uuid.UUID] = mapped_column(
        Uuid(as_uuid=True),
        ForeignKey("reservation_batches.id", ondelete="CASCADE"),
        nullable=False,
    )
    batch_no: Mapped[str] = mapped_column(String(64), nullable=False)
    # 预留时提交的原始序列号（保留大小写）
    serial: Mapped[str] = mapped_column(String(128), nullable=False)
    # 归一化序列号，查重忽略大小写
    serial_norm: Mapped[str] = mapped_column(String(128), nullable=False)
    # 凭批号成功登记后写入，之后该预留不再占用号码
    consumed_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, server_default=func.now()
    )

    batch: Mapped[ReservationBatch] = relationship(back_populates="reservations")
