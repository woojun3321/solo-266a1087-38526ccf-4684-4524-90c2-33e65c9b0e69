"""Pydantic 请求 / 响应模型。"""
import uuid
from datetime import datetime

from pydantic import (
    AliasChoices,
    BaseModel,
    Field,
    computed_field,
    field_validator,
)

from app.config import MAX_BATCH_SERIALS
from app.serials import validate_serial


class DeviceCreate(BaseModel):
    serial: str = Field(..., min_length=1, max_length=128, description="设备序列号")
    batch_no: str | None = Field(
        None,
        min_length=1,
        max_length=64,
        validation_alias=AliasChoices("batch_no", "batch_number"),
        description="可选：凭此批预留登记；带批号时号码必须仍由该批有效预留",
    )

    @field_validator("serial")
    @classmethod
    def _check_serial(cls, value: str) -> str:
        return validate_serial(value)


class MaintenanceCreate(BaseModel):
    description: str = Field(..., min_length=1, description="检修内容")


class MaintenanceOut(BaseModel):
    id: uuid.UUID
    device_id: uuid.UUID
    description: str
    created_at: datetime

    model_config = {"from_attributes": True}


class DeviceOut(BaseModel):
    id: uuid.UUID
    serial: str
    serial_norm: str
    status: str
    merged_into_id: uuid.UUID | None
    created_at: datetime

    model_config = {"from_attributes": True}


class DeviceDetail(DeviceOut):
    maintenances: list[MaintenanceOut] = Field(default_factory=list)


class MergeRequest(BaseModel):
    serial: str = Field(..., min_length=1, max_length=128)
    keep_device_id: uuid.UUID

    @field_validator("serial")
    @classmethod
    def _check_serial(cls, value: str) -> str:
        return validate_serial(value)


class MergeResult(BaseModel):
    kept_device_id: uuid.UUID
    removed_device_ids: list[uuid.UUID]
    migrated_maintenance_count: int


class DuplicateGroup(BaseModel):
    serial_norm: str
    variants: list[str]
    device_count: int
    maintenance_count: int
    devices: list[DeviceOut]


class UniqueConstraintStatus(BaseModel):
    index_name: str
    exists: bool
    is_valid: bool
    is_unique: bool


# ---------------------------------------------------------------------------
# 批量预留
# ---------------------------------------------------------------------------
class ReservationCreate(BaseModel):
    serials: list[str] = Field(
        ...,
        min_length=1,
        validation_alias=AliasChoices("serials", "serial_numbers"),
        description="到货单上的序列号列表",
    )
    ttl_seconds: int = Field(
        ...,
        gt=0,
        validation_alias=AliasChoices(
            "ttl_seconds", "reserve_seconds", "duration_seconds"
        ),
        description="预留时长（秒），从提交时刻起算；也可写 duration_seconds",
    )

    @field_validator("serials")
    @classmethod
    def _check_serials(cls, value: list[str]) -> list[str]:
        if len(value) > MAX_BATCH_SERIALS:
            raise ValueError(f"单批最多 {MAX_BATCH_SERIALS} 个序列号")
        return [validate_serial(item) for item in value]


class ReservationOut(BaseModel):
    serial: str
    serial_norm: str
    consumed_at: datetime | None

    @computed_field
    @property
    def consumed(self) -> bool:
        return self.consumed_at is not None

    model_config = {"from_attributes": True}


class ReservationBatchOut(BaseModel):
    batch_id: uuid.UUID
    batch_no: str
    reserved_seconds: int
    reserved_at: datetime
    expires_at: datetime
    # 以下为查询时的派生状态
    expired: bool
    serial_count: int
    remaining_count: int
    reservations: list[ReservationOut] = Field(default_factory=list)

    model_config = {"from_attributes": True}


class ReservationBatchSummary(BaseModel):
    """提交预留成功后的响应：批号 + 到期时间。"""

    batch_no: str
    expires_at: datetime
    serial_count: int
    reserved_seconds: int

    model_config = {"from_attributes": True}
