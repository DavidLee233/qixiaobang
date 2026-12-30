"""进程内的高维坐标合法性记录，不保存向量、正文、主体标识或授权决定。"""

from collections import OrderedDict
from hashlib import sha256
from threading import Lock

from pydantic_core import SchemaValidator, core_schema

# 冷页按 JSON 校验，与 ORM 行的 Python 校验共用同一数值约束。禁止布尔、
# 字符串和非有限值；严格验证结果只用于判断，不替代原始整数参与打分或写回。
FINITE_ROW = SchemaValidator(
    core_schema.list_schema(core_schema.float_schema(strict=True, allow_inf_nan=False), strict=True)
)


# 满表后采用双位置插入：每八个新摘要只让一个直接进入最近端，其余先在
# 淘汰端试用。每组轮换保留位置，不需要随机数、第二份键表或按企业增长的计数。
_ADMISSION_PERIOD = 8


class ValidationMarks:
    """仅接受固定长度的组合摘要。进程重启或逐出只导致重新校验，不触发补建。

    一次请求只在判断与登记时锁住字典，不能持锁执行 SQL 或解析向量。
    同一内容并发未命中允许重复校验；写入幂等。事务回滚不需要撤销标记：
    它只说明特定字节已通过严格数值检查，不能证明该行仍存在或允许访问。
    """

    def __init__(self, limit: int):
        self._limit = limit
        self._keys: OrderedDict[bytes, None] = OrderedDict()
        self._overflow = 0
        self._lock = Lock()

    def peek(self, key: bytes) -> bool:
        """扩窗预判不提升淘汰顺序。预读后可能回退，未实际处理的行不能挤走热项。"""
        with self._lock:
            return key in self._keys

    def contains(self, key: bytes) -> bool:
        with self._lock:
            if key not in self._keys:
                return False
            self._keys.move_to_end(key)
            return True

    def remember(self, key: bytes) -> None:
        """未满时照常填充，命中或并发重复登记始终提升到最近端。

        顺序循环扫描比容量多一条时，普通 LRU 每次会逐出下一条即将用到的
        摘要。大表溢出后，多数新键先放在最旧端，让下一次失配优先挤掉试用
        项；周期性保留一个新键，使工作集切换后旧键仍会退出。相比固定分桶，
        容量以内不会因桶间分布不均提前失配。小于一个周期的表保留严格 LRU。
        """
        with self._lock:
            self._keys[key] = None
            self._keys.move_to_end(key)
            if len(self._keys) <= self._limit:
                return
            self._keys.popitem(last=False)
            if self._limit >= _ADMISSION_PERIOD:
                # 若每组固定保留末项，两家企业逐条交替失配时只会保留后一家。
                # 八组依次选第 8、7、…、1 位，仍每组只保留一个；仅在满表
                # 新增时推进，重复登记不会额外消耗名额。位置与字典共用短锁。
                group, slot = divmod(self._overflow, _ADMISSION_PERIOD)
                self._overflow = (self._overflow + 1) % (_ADMISSION_PERIOD * _ADMISSION_PERIOD)
                if slot != _ADMISSION_PERIOD - 1 - group:
                    self._keys.move_to_end(key, last=False)


def validation_key(
    tenant: str, owner: str, space: str, dimensions: int, source: str, content_digest: bytes
) -> bytes:
    """主体、来源、模型空间和维度分区；版本和指纹由调用方逐次比对最新来源。

    标识来自持久化 UUID 及固定十六进制摘要，使用数据库文本不允许的 NUL
    分隔各字段。只存最终 32 字节；原文摘要只随本页读投影短暂存在。
    """
    scope = "\0".join((tenant, owner, space, str(dimensions), source, ""))
    return sha256(scope.encode("utf-8") + content_digest).digest()


# 固定每个工作进程的上限，不随企业数增长，也不向外部缓存写入派生资料。
validated = ValidationMarks(32768)
