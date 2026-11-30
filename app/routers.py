"""HTTP 路由。"""
import uuid

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app import reservations, services
from app.database import get_db
from app.schemas import (
    DeviceCreate,
    DeviceDetail,
    DeviceOut,
    DuplicateGroup,
    MaintenanceCreate,
    MaintenanceOut,
    MergeRequest,
    MergeResult,
    ReservationBatchOut,
    ReservationBatchSummary,
    ReservationCreate,
    ReservationOut,
    UniqueConstraintStatus,
)

router = APIRouter()


# ---------------------------------------------------------------------------
# 设备
# ---------------------------------------------------------------------------
@router.post("/devices", response_model=DeviceOut, status_code=201)
def create_device(
    payload: DeviceCreate,
    batch_no: str | None = Query(
        None, description="也可用查询参数传批号，等价于 body 中的 batch_no"
    ),
    db: Session = Depends(get_db),
):
    # body 里的批号优先；查询参数形式方便安装人员按批号批量调用
    effective_batch_no = payload.batch_no or batch_no
    return services.register_device(
        db, payload.serial, effective_batch_no
    )


@router.get("/devices", response_model=list[DeviceOut])
def list_devices(
    include_removed: bool = Query(False, description="是否包含已归并移除的设备"),
    db: Session = Depends(get_db),
):
    return services.list_devices(db, include_removed=include_removed)


@router.get("/devices/{device_id}", response_model=DeviceDetail)
def get_device(device_id: uuid.UUID, db: Session = Depends(get_db)):
    return services.get_device_detail(db, device_id)


# ---------------------------------------------------------------------------
# 检修
# ---------------------------------------------------------------------------
@router.post(
    "/devices/{device_id}/maintenances",
    response_model=MaintenanceOut,
    status_code=201,
)
def add_maintenance(
    device_id: uuid.UUID,
    payload: MaintenanceCreate,
    db: Session = Depends(get_db),
):
    return services.add_maintenance(db, device_id, payload.description)


# ---------------------------------------------------------------------------
# 重号查询与归并
# ---------------------------------------------------------------------------
@router.get("/duplicates", response_model=list[DuplicateGroup])
def get_duplicates(db: Session = Depends(get_db)):
    return services.find_duplicate_groups(db)


@router.post("/merge", response_model=MergeResult)
def merge_devices(payload: MergeRequest, db: Session = Depends(get_db)):
    return services.merge_devices(db, payload.serial, payload.keep_device_id)


# ---------------------------------------------------------------------------
# 批量预留
# ---------------------------------------------------------------------------
@router.post(
    "/reservations",
    response_model=ReservationBatchSummary,
    status_code=201,
    summary="提交一批序列号预留，返回批号与到期时间",
)
@router.post(
    "/reservation-batches",
    response_model=ReservationBatchSummary,
    status_code=201,
    include_in_schema=False,
)
def create_reservation(
    payload: ReservationCreate, db: Session = Depends(get_db)
):
    batch = reservations.create_reservation_batch(
        db, payload.serials, payload.ttl_seconds
    )
    return ReservationBatchSummary(
        batch_no=batch.batch_no,
        expires_at=batch.expires_at,
        serial_count=len({s.upper() for s in payload.serials}),
        reserved_seconds=batch.reserved_seconds,
    )


@router.get("/reservations/{batch_no}", response_model=ReservationBatchOut)
@router.get(
    "/reservation-batches/{batch_no}",
    response_model=ReservationBatchOut,
    include_in_schema=False,
)
def get_reservation(batch_no: str, db: Session = Depends(get_db)):
    detail = reservations.get_reservation_batch(db, batch_no)
    batch = detail["batch"]
    return ReservationBatchOut(
        batch_id=batch.id,
        batch_no=batch.batch_no,
        reserved_seconds=batch.reserved_seconds,
        reserved_at=batch.reserved_at,
        expires_at=batch.expires_at,
        expired=detail["expired"],
        serial_count=len(detail["reservations"]),
        remaining_count=detail["remaining_count"],
        reservations=[
            ReservationOut.model_validate(item)
            for item in detail["reservations"]
        ],
    )


# ---------------------------------------------------------------------------
# 数据库级唯一约束
# ---------------------------------------------------------------------------
@router.get("/unique-constraint", response_model=UniqueConstraintStatus)
def unique_constraint_status(db: Session = Depends(get_db)):
    return services.get_unique_index_status(db)


@router.post("/unique-constraint/enable", response_model=UniqueConstraintStatus)
def enable_unique_constraint(db: Session = Depends(get_db)):
    return services.enable_unique_constraint(db)
