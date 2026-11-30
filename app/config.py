"""运行参数，全部通过环境变量覆盖。"""
import os

DATABASE_URL = os.getenv(
    "DATABASE_URL",
    "postgresql+psycopg://app:app@localhost:5432/snm",
)

# 序列号只允许英文字母和数字，长度上限
SERIAL_MAX_LENGTH = 128

# 归并重号清理完成后启用的数据库级唯一索引名
UNIQUE_INDEX_NAME = "ux_devices_serial_norm_active"

# 批量预留批号前缀；批号形如 B20261130-1A2B3C4D
BATCH_NO_PREFIX = "B"

# 单次批量预留最多接受的序列号数量。
# 一批预留会在单个事务内按号加咨询锁，PostgreSQL 默认
# max_locks_per_transaction=64、max_connections=100，锁槽位约 6400 个；
# 取 1000 留足并发余量。更大的到货单可调高数据库参数后再放宽此上限。
MAX_BATCH_SERIALS = 1000
