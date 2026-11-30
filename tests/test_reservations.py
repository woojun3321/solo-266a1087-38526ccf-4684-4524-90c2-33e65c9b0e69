"""批量预留：整批原子性、登记消耗、过期释放、重启持久化与并发复查。"""
import threading
import time

import pytest
from sqlalchemy import select, text

from app.database import SessionLocal, engine
from app.exceptions import BatchExpiredError
from app.models import Device, Reservation, ReservationBatch
from app.services import register_device


def reserve(client, serials, ttl_seconds=3600):
    return client.post(
        "/api/v1/reservations",
        json={"serials": serials, "ttl_seconds": ttl_seconds},
    )


def register(client, serial, batch_no=None):
    body = {"serial": serial}
    if batch_no is not None:
        body["batch_no"] = batch_no
    return client.post("/api/v1/devices", json=body)


def expire_batch(batch_no: str) -> None:
    """把批次的到期时间改到过去，模拟时间流逝。"""
    with SessionLocal() as session:
        batch = session.scalar(
            select(ReservationBatch).where(
                ReservationBatch.batch_no == batch_no
            )
        )
        batch.expires_at = session.scalar(
            text("SELECT clock_timestamp() - interval '1 second'")
        )
        session.commit()


# ---------------------------------------------------------------------------
# 提交预留
# ---------------------------------------------------------------------------
def test_reserve_returns_batch_no_and_expiry(client):
    r = reserve(client, ["Abc123", "DEF456"], ttl_seconds=600)
    assert r.status_code == 201, r.text
    data = r.json()
    assert data["batch_no"]
    assert data["serial_count"] == 2
    assert data["reserved_seconds"] == 600

    detail = client.get(f"/api/v1/reservations/{data['batch_no']}").json()
    assert detail["expired"] is False
    assert detail["remaining_count"] == 2
    assert {item["serial_norm"] for item in detail["reservations"]} == {
        "ABC123",
        "DEF456",
    }


def test_reserve_rejects_whole_batch_on_duplicate_within_batch(client):
    r = reserve(client, ["Abc123", "def456", "ABC123"])
    assert r.status_code == 409
    assert r.json()["code"] == "serial_conflict"
    assert r.json()["reason"] == "duplicate_in_batch"
    assert client.get("/api/v1/devices").json() == []


def test_reserve_rejects_whole_batch_when_serial_in_service(client):
    ok = register(client, "InUse001")
    assert ok.status_code == 201

    r = reserve(client, ["Fresh001", "inuse001"])
    assert r.status_code == 409
    payload = r.json()
    assert payload["code"] == "serial_conflict"
    assert payload["reason"] == "device_exists"
    assert payload["serial"] == "inuse001"

    # 整批拒绝：Fresh001 也不能被留下预留
    assert register(client, "Fresh001").status_code == 201


def test_reserve_rejects_whole_batch_when_serial_reserved_by_other_batch(client):
    first = reserve(client, ["Pump001"], ttl_seconds=600)
    assert first.status_code == 201
    first_no = first.json()["batch_no"]

    second = reserve(client, ["Other001", "pump001"])
    assert second.status_code == 409
    payload = second.json()
    assert payload["reason"] == "reserved"
    assert payload["reserved_batch_no"] == first_no

    # 第二个批一个号也没留：Other001 仍可被普通登记
    assert register(client, "Other001").status_code == 201


def test_reserve_validates_serial_rules(client):
    r = reserve(client, ["ok001", "bad-002"])
    assert r.status_code == 422  # 与其他接口一致：非法序列号由请求校验拦截
    assert reserve(client, ["ok003"], ttl_seconds=0).status_code == 422


# ---------------------------------------------------------------------------
# 普通登记 vs 有效预留
# ---------------------------------------------------------------------------
def test_plain_registration_cannot_take_reserved_serial(client):
    batch_no = reserve(client, ["Keep001"]).json()["batch_no"]

    blocked = register(client, "KEEP001")
    assert blocked.status_code == 409
    assert blocked.json()["code"] == "serial_conflict"
    assert blocked.json()["reserved_batch_no"] == batch_no

    # 预留未被消耗，批次仍可登记
    assert register(client, "keep001", batch_no).status_code == 201


def test_plain_registration_of_other_serial_does_not_wait_for_batch(client):
    reserve(client, ["Busy001"], ttl_seconds=600)
    started = time.monotonic()
    assert register(client, "Free001").status_code == 201
    assert time.monotonic() - started < 5


# ---------------------------------------------------------------------------
# 凭批号登记
# ---------------------------------------------------------------------------
def test_registration_with_batch_consumes_only_that_serial(client):
    batch_no = reserve(client, ["Unit001", "Unit002"]).json()["batch_no"]

    r1 = register(client, "unit001", batch_no)
    assert r1.status_code == 201, r1.text
    assert r1.json()["serial"] == "unit001"

    detail = client.get(f"/api/v1/reservations/{batch_no}").json()
    consumed = {i["serial_norm"]: i["consumed"] for i in detail["reservations"]}
    assert consumed == {"UNIT001": True, "UNIT002": False}
    assert detail["remaining_count"] == 1

    # 同一预留不能再用一次
    again = register(client, "Unit001", batch_no)
    assert again.status_code == 409
    assert again.json()["code"] == "reservation_consumed"

    # 批内其他号码照常登记
    assert register(client, "UNIT002", batch_no).status_code == 201


def test_batch_registration_does_not_override_existing_device(client):
    """先被普通登记（预留到期后）再凭批号登记被拒，不会制造重复。"""
    batch_no = reserve(client, ["Taken01"], ttl_seconds=600).json()["batch_no"]
    expire_batch(batch_no)
    assert register(client, "taken01").status_code == 201

    r = register(client, "Taken01", batch_no)
    assert r.status_code == 409
    # 过期批号优先于“已存在”报出，结果同样是不覆盖已有设备
    assert r.json()["code"] == "batch_expired"

    devices = client.get("/api/v1/devices").json()
    assert [d["serial_norm"] for d in devices] == ["TAKEN01"]


def test_registration_with_batch_rejects_serial_outside_batch(client):
    batch_no = reserve(client, ["Inside01"]).json()["batch_no"]
    r = register(client, "Outside01", batch_no)
    assert r.status_code == 409
    assert r.json()["code"] == "serial_not_reserved"
    assert r.json()["batch_no"] == batch_no


def test_registration_with_unknown_batch_is_404(client):
    r = register(client, "Any001", "B-NOT-EXIST")
    assert r.status_code == 404
    assert r.json()["code"] == "batch_not_found"


def test_failed_registration_does_not_consume_reservation(client, monkeypatch):
    batch_no = reserve(client, ["Retry001"]).json()["batch_no"]

    # 让写设备时 flush 失败，模拟登记过程中的故障
    original_flush = Device.__mapper__  # noqa: F841  (仅占位说明)

    from sqlalchemy.orm import Session

    real_flush = Session.flush
    calls = {"n": 0}

    def flaky_flush(self, *args, **kwargs):
        calls["n"] += 1
        if calls["n"] == 1:
            raise RuntimeError("simulated failure")
        return real_flush(self, *args, **kwargs)

    monkeypatch.setattr(Session, "flush", flaky_flush)
    with SessionLocal() as session:
        with pytest.raises(RuntimeError):
            register_device(session, "retry001", batch_no)
        session.rollback()
    monkeypatch.undo()

    # 预留未被消耗，仍可重试
    detail = client.get(f"/api/v1/reservations/{batch_no}").json()
    assert detail["remaining_count"] == 1
    assert register(client, "Retry001", batch_no).status_code == 201


def test_registration_with_expired_batch_rejected_even_if_serial_free(client):
    batch_no = reserve(client, ["Late001"]).json()["batch_no"]
    expire_batch(batch_no)

    expired = register(client, "Late001", batch_no)
    assert expired.status_code == 409
    assert expired.json()["code"] == "batch_expired"

    # 号码本身是空着的，但不能用过期批号登记
    assert client.get("/api/v1/devices").json() == []

    # 过期后可以普通登记
    assert register(client, "late001").status_code == 201


# ---------------------------------------------------------------------------
# 到期
# ---------------------------------------------------------------------------
def test_expired_reservation_releases_serial(client):
    batch_no = reserve(client, ["Free001"]).json()["batch_no"]

    expired = register(client, "Free001")
    assert expired.status_code == 409

    expire_batch(batch_no)

    detail = client.get(f"/api/v1/reservations/{batch_no}").json()
    assert detail["expired"] is True
    assert detail["remaining_count"] == 0

    assert register(client, "free001").status_code == 201


def test_expired_serial_can_be_reserved_again(client):
    old = reserve(client, ["Again01"], ttl_seconds=600).json()["batch_no"]
    expire_batch(old)

    new = reserve(client, ["again01"], ttl_seconds=600)
    assert new.status_code == 201
    assert new.json()["batch_no"] != old


def test_expired_batch_cannot_be_revived_by_consumption(client):
    batch_no = reserve(client, ["Old001"]).json()["batch_no"]
    expire_batch(batch_no)
    assert register(client, "Old001", batch_no).status_code == 409
    with SessionLocal() as session:
        consumed = session.scalars(
            select(Reservation.consumed_at).where(
                Reservation.batch_no == batch_no
            )
        ).all()
        assert consumed == [None]


# ---------------------------------------------------------------------------
# 重启后仍然有效
# ---------------------------------------------------------------------------
def test_reservation_survives_service_restart(client):
    from fastapi.testclient import TestClient

    from app.main import app

    batch_no = reserve(client, ["Durable01"]).json()["batch_no"]

    # 新建应用实例模拟进程重启：内存状态全无，只依赖数据库
    with TestClient(app) as fresh:
        detail = fresh.get(f"/api/v1/reservations/{batch_no}").json()
        assert detail["expired"] is False
        assert detail["remaining_count"] == 1
        assert register(fresh, "Durable01", batch_no).status_code == 201


# ---------------------------------------------------------------------------
# 并发
# ---------------------------------------------------------------------------
def test_concurrent_plain_registration_waits_and_respects_reservation(client):
    """同号请求等待时，轮到它办理再检查：预留仍在 -> 后到的普通登记被拒。"""
    serial = "Contend01"
    batch_no = reserve(client, [serial], ttl_seconds=600).json()["batch_no"]

    results: list[int] = []
    barrier = threading.Barrier(2)

    def use_batch():
        barrier.wait()
        results.append(register(client, serial, batch_no).status_code)

    def plain():
        barrier.wait()
        results.append(register(client, serial).status_code)

    threads = [
        threading.Thread(target=use_batch),
        threading.Thread(target=plain),
    ]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert sorted(results) == [201, 409]
    devices = client.get("/api/v1/devices").json()
    assert len(devices) == 1
    assert devices[0]["serial"].upper() == serial.upper()


def test_concurrent_reservations_of_same_serial_only_one_wins(client):
    results: list[int] = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(reserve(client, ["Shared01"], ttl_seconds=600).status_code)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count(201) == 1
    assert results.count(409) == 7


def test_concurrent_consumption_of_same_reservation_only_one_succeeds(client):
    batch_no = reserve(client, ["Race001"], ttl_seconds=600).json()["batch_no"]
    results: list[int] = []
    barrier = threading.Barrier(8)

    def worker():
        barrier.wait()
        results.append(register(client, "Race001", batch_no).status_code)

    threads = [threading.Thread(target=worker) for _ in range(8)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()

    assert results.count(201) == 1
    assert results.count(409) == 7
    with SessionLocal() as session:
        consumed = session.scalar(
            select(Reservation.consumed_at).where(
                Reservation.batch_no == batch_no,
                Reservation.serial_norm == "RACE001",
            )
        )
        assert consumed is not None


def test_expiry_is_rechecked_after_waiting_on_lock(client):
    """持锁期间预留到期：等到锁的批登记应按“办理时刻”判定为过期。"""
    batch_no = reserve(client, ["Timing01"], ttl_seconds=600).json()["batch_no"]
    holder = SessionLocal()
    try:
        # 先占住该序列号的事务级咨询锁
        holder.execute(
            text("SELECT pg_advisory_xact_lock(:k)"),
            {"k": _lock_key("TIMING01")},
        )
        outcome: dict[str, object] = {}

        def attempt():
            with SessionLocal() as session:
                try:
                    register_device(session, "Timing01", batch_no)
                    outcome["result"] = "ok"
                except BatchExpiredError as exc:
                    outcome["result"] = exc
                except Exception as exc:  # noqa: BLE001
                    outcome["result"] = exc

        worker = threading.Thread(target=attempt)
        worker.start()
        time.sleep(0.3)  # 确保工作线程已阻塞在咨询锁上
        expire_batch(batch_no)  # 等待期间到期
        holder.commit()  # 放锁
        worker.join(timeout=10)
    finally:
        holder.rollback()
        holder.close()

    assert isinstance(outcome["result"], BatchExpiredError), outcome
    with SessionLocal() as session:
        assert session.scalar(
            select(Device.id).where(Device.serial_norm == "TIMING01")
        ) is None


def _lock_key(serial_norm: str) -> int:
    from app.serials import advisory_lock_key

    return advisory_lock_key(serial_norm)
