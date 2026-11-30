"""领域异常，由路由层统一翻译成 HTTP 响应。"""


class DomainError(Exception):
    """业务错误基类。"""

    code = "domain_error"
    http_status = 400


class InvalidSerialError(DomainError):
    code = "invalid_serial"
    http_status = 422


class SerialConflictError(DomainError):
    """已有号（忽略大小写）、批内重号或号码被有效预留占用，拒绝登记 / 预留。"""

    code = "serial_conflict"
    http_status = 409

    def __init__(
        self,
        message: str,
        *,
        existing_device_id=None,
        serial=None,
        reserved_batch_no=None,
        reason=None,
    ):
        super().__init__(message)
        self.existing_device_id = existing_device_id
        self.serial = serial
        self.reserved_batch_no = reserved_batch_no
        self.reason = reason


class DeviceNotFoundError(DomainError):
    code = "device_not_found"
    http_status = 404


class DeviceRemovedError(DomainError):
    """向已移除的 ID 登记检修时抛出。"""

    code = "device_removed"
    http_status = 410

    def __init__(self, message: str, *, merged_into_id=None):
        super().__init__(message)
        self.merged_into_id = merged_into_id


class NoDuplicatesError(DomainError):
    """指定序列号下没有重号组，或保留 ID 不在组内。"""

    code = "no_duplicates"
    http_status = 404


class DuplicatesRemainingError(DomainError):
    """启用数据库唯一约束前发现仍有重号。"""

    code = "duplicates_remaining"
    http_status = 409


class UniqueIndexBuildError(DomainError):
    code = "unique_index_build_failed"
    http_status = 409


class InvalidReservationError(DomainError):
    """预留参数不合法（如预留时长非正数）。"""

    code = "invalid_reservation"
    http_status = 422


class BatchNotFoundError(DomainError):
    """批号不存在。"""

    code = "batch_not_found"
    http_status = 404


class BatchExpiredError(DomainError):
    """批号已到期，不能再凭它登记。过期未登记的号已自动释放。"""

    code = "batch_expired"
    http_status = 409

    def __init__(self, message: str, *, batch_no=None, expires_at=None):
        super().__init__(message)
        self.batch_no = batch_no
        self.expires_at = expires_at


class SerialNotReservedError(DomainError):
    """带批号登记，但该号码不在这批预留里。"""

    code = "serial_not_reserved"
    http_status = 409

    def __init__(self, message: str, *, serial=None, batch_no=None):
        super().__init__(message)
        self.serial = serial
        self.batch_no = batch_no


class ReservationConsumedError(DomainError):
    """该号码已凭此批预留完成登记，预留已被消耗。"""

    code = "reservation_consumed"
    http_status = 409

    def __init__(self, message: str, *, serial=None, batch_no=None,
                 existing_device_id=None):
        super().__init__(message)
        self.serial = serial
        self.batch_no = batch_no
        self.existing_device_id = existing_device_id
