"""批量预留：运维按到货单一次性预留一批序列号，安装人员凭批号逐台登记。

设计要点
--------
* 批号与每条预留都落 PostgreSQL，未到期预留在服务重启后继续有效；
* 判定“有效预留”只看 ``expires_at`` 与 ``consumed_at``，不依赖进程内状态；
* 预留时长从提交时刻起算，到期时间写库，所有服务实例看到同一份时间；
* 与普通登记 / 归并使用同一套序列号咨询锁，同号请求串行化；
* 一批多号按归一化序列号排序加锁，避免两批交叉加锁死锁；
* 拿到锁之后再用 ``clock_timestamp()`` 取当前时刻复查占用与到期，
  因此排队等待过的请求以“轮到它办理时”的状态为准。
"""
import secrets
import uuid
from datetime import datetime, timedelta

from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session

from app.config import BATCH_NO_PREFIX
from app.exceptions import (
    BatchExpiredError,
    BatchNotFoundError,
    InvalidReservationError,
    InvalidSerialError,
    ReservationConsumedError,
    SerialConflictError,
    SerialNotReservedError,
)
from app.models import (
    STATUS_ACTIVE,
    Device,
    Reservation,
    ReservationBatch,
)
from app.serials import (
    normalize_serial,
    serial_xact_locks_ordered,
    validate_serial,
)


def db_now(session: Session) -> datetime:
    """数据库当前时刻。

    使用 ``clock_timestamp()``（语句执行时取时）而非 ``now()``（事务开始时间）：
    请求若在咨询锁上排队，拿到锁后再取时间，才能按“轮到它办理”的时刻判断
    预留是否已到期。
    """
    return session.scalar(select(func.clock_timestamp()))


def _generate_batch_no(now: datetime) -> str:
    """批号：日期 + 随机串，便于肉眼识别到货日，同时避免可预测性。"""
    return f"{BATCH_NO_PREFIX}{now:%Y%m%d}{secrets.token_hex(8).upper()}"


def _normalize_batch_serials(serials: list[str]) -> dict[str, str]:
    """校验并归一化一批序列号，返回 ``{norm: 原始写法}``。

    批内出现重号（忽略大小写）立即拒绝整批。
    """
    normalized: dict[str, str] = {}
    for raw in serials:
        try:
            validate_serial(raw)
        except ValueError as exc:
            raise InvalidSerialError(str(exc)) from exc
        norm = normalize_serial(raw)
        if norm in normalized:
            raise SerialConflictError(
                f"批内序列号重复（忽略大小写）：{normalized[norm]} / {raw}",
                serial=raw,
                reason="duplicate_in_batch",
            )
        normalized[norm] = raw
    return normalized


def _reservation_batch_or_404(session: Session, batch_no: str) -> ReservationBatch:
    """按批号查找批次；若传入的是批次 UUID 也一并支持。"""
    stmt = select(ReservationBatch).where(
        ReservationBatch.batch_no == batch_no
    )
    try:
        batch_uuid = uuid.UUID(batch_no)
    except (ValueError, AttributeError, TypeError):
        batch_uuid = None
    if batch_uuid is not None:
        stmt = select(ReservationBatch).where(
            or_(
                ReservationBatch.batch_no == batch_no,
                ReservationBatch.id == batch_uuid,
            )
        )
    batch = session.scalar(stmt)
    if batch is None:
        raise BatchNotFoundError(f"批号 {batch_no} 不存在")
    return batch


# ---------------------------------------------------------------------------
# 提交 / 查询预留
# ---------------------------------------------------------------------------
def create_reservation_batch(
    session: Session, serials: list[str], ttl_seconds: int
) -> ReservationBatch:
    """提交一批预留：要么整批成功，要么一个号也不留。"""
    if not isinstance(ttl_seconds, int) or ttl_seconds <= 0:
        raise InvalidReservationError("预留时长必须为正整数秒")

    normalized = _normalize_batch_serials(serials)
    if not normalized:
        raise InvalidReservationError("预留序列号列表不能为空")
    norms = sorted(normalized)

    try:
        return _create_batch_locked(session, normalized, norms, ttl_seconds)
    except Exception:
        session.rollback()
        raise


def _create_batch_locked(
    session: Session,
    normalized: dict[str, str],
    norms: list[str],
    ttl_seconds: int,
) -> ReservationBatch:
    # 按固定顺序锁住批内全部序列号：与普通登记、凭批号登记互斥，
    # 也与另一批预留互斥（固定顺序避免交叉加锁死锁）。
    with serial_xact_locks_ordered(session, norms):
        # 加锁后取当前时间：等待过锁的请求在这里拿到的是最新时刻
        now = db_now(session)

        existing_device = session.execute(
            select(Device.serial_norm, Device.id, Device.serial)
            .where(
                Device.serial_norm.in_(norms),
                Device.status == STATUS_ACTIVE,
            )
            .order_by(Device.serial_norm)
            .limit(1)
        ).first()
        if existing_device is not None:
            norm, device_id, serial = existing_device
            raise SerialConflictError(
                f"序列号 {normalized[norm]} 已在役（忽略大小写），整批拒绝",
                serial=normalized[norm],
                existing_device_id=device_id,
                reason="device_exists",
            )

        # 其他批的有效预留同样占用号码；过期或已登记的预留不再占用
        occupied = session.execute(
            select(Reservation.serial_norm, Reservation.batch_no)
            .join(
                ReservationBatch,
                ReservationBatch.id == Reservation.batch_id,
            )
            .where(
                Reservation.serial_norm.in_(norms),
                Reservation.consumed_at.is_(None),
                ReservationBatch.expires_at > now,
            )
            .order_by(Reservation.serial_norm)
            .limit(1)
        ).first()
        if occupied is not None:
            norm, holder_batch_no = occupied
            raise SerialConflictError(
                f"序列号 {normalized[norm]} 已被批号 {holder_batch_no} 有效预留，整批拒绝",
                serial=normalized[norm],
                reserved_batch_no=holder_batch_no,
                reason="reserved",
            )

        batch = ReservationBatch(
            batch_no=_generate_batch_no(now),
            reserved_seconds=ttl_seconds,
            reserved_at=now,
            expires_at=now + timedelta(seconds=ttl_seconds),
        )
        session.add(batch)
        session.flush()

        for norm in norms:
            session.add(
                Reservation(
                    batch_id=batch.id,
                    batch_no=batch.batch_no,
                    serial=normalized[norm],
                    serial_norm=norm,
                )
            )
        session.flush()
        session.commit()
        session.refresh(batch)
        return batch


def get_reservation_batch(session: Session, batch_no: str) -> dict:
    """查询批号详情：过期状态与剩余可登记号码数按当前时刻计算。"""
    batch = _reservation_batch_or_404(session, batch_no)
    now = db_now(session)
    expired = batch.expires_at <= now
    reservations = list(
        session.scalars(
            select(Reservation)
            .where(Reservation.batch_id == batch.id)
            .order_by(Reservation.serial_norm)
        )
    )
    return {
        "batch": batch,
        "reservations": reservations,
        "expired": expired,
        "remaining_count": 0
        if expired
        else sum(1 for item in reservations if item.consumed_at is None),
    }


# ---------------------------------------------------------------------------
# 登记时的预留校验
# ---------------------------------------------------------------------------
def ensure_serial_not_reserved(session: Session, norm: str, now: datetime) -> None:
    """普通登记：号码正被有效预留时拒绝，不占用他人的预留。"""
    occupied = session.execute(
        select(Reservation.batch_no)
        .join(ReservationBatch, ReservationBatch.id == Reservation.batch_id)
        .where(
            Reservation.serial_norm == norm,
            Reservation.consumed_at.is_(None),
            ReservationBatch.expires_at > now,
        )
        .limit(1)
    ).first()
    if occupied is not None:
        raise SerialConflictError(
            f"序列号已被批号 {occupied[0]} 有效预留，普通登记不能占用",
            reserved_batch_no=occupied[0],
            reason="reserved",
        )


def validate_reservation_for_registration(
    session: Session, batch_no: str, serial: str, norm: str, now: datetime
) -> Reservation:
    """凭批号登记前校验预留，返回待消耗的预留（本身不修改数据）。

    校验顺序：批号存在 -> 未到期 -> 号码在批内 -> 预留未被消耗。
    即使号码当前空着，过期批号也不能用来登记。
    """
    batch = _reservation_batch_or_404(session, batch_no)
    if batch.expires_at <= now:
        raise BatchExpiredError(
            f"批号 {batch_no} 已于 {batch.expires_at.isoformat()} 到期，"
            "过期预留不能再登记",
            batch_no=batch_no,
            expires_at=batch.expires_at,
        )

    reservation = session.scalar(
        select(Reservation).where(
            Reservation.batch_id == batch.id,
            Reservation.serial_norm == norm,
        )
    )
    if reservation is None:
        raise SerialNotReservedError(
            f"序列号 {serial} 不在批号 {batch_no} 的预留清单内",
            serial=serial,
            batch_no=batch_no,
        )

    if reservation.consumed_at is not None:
        raise ReservationConsumedError(
            f"序列号 {serial} 已凭批号 {batch_no} 登记过，预留已被消耗",
            serial=serial,
            batch_no=batch_no,
        )

    return reservation


def consume_reservation(reservation: Reservation, now: datetime) -> None:
    """标记预留已消耗；与设备写入处于同一事务，登记失败会一并回滚。"""
    reservation.consumed_at = now
