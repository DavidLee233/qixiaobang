"""按单人单轮的锁竞争和已提交成本调整维护窗口，不持有会话、身份或记忆数据。"""

from math import isfinite

MAX_BATCH_ROWS = 256
# 扩窗只用于高维摘要命中的短投影。上限独立于冷批、每页验源和整轮写预算。
HOT_WINDOW_ROWS = 2 * MAX_BATCH_ROWS
_HOT_SECONDS = 0.080
_PAGE_ROWS = 64
# 合成对照可冻结到上一版策略，运行中不允许由请求配置。
COLD_RELIEF = True
# 上轮高熵样本：冷读每 256 条约 200 ms，已验证热页约 25 ms。按 64 条
# 约 19 ms 区分可扩大的快批与昂贵的冷批，仅作调度反馈，不是事务超时。
_FAST_SECONDS_PER_ROW = 0.00030


class AdaptiveBatch:
    """控制下一段最多扫描的行数。实际尾段、全轮修复预算与授权由外层独立限制。

    不以耗时猜测争用；已知本人行被占用时先缩到一页。持续争用且排队成本
    超过处理成本时改用两页，避免小事务反复排队拖慢下一轮。快批或连续
    两次无冲突可逐档恢复，避免热标记核验长期以小事务运行。
    """

    def __init__(self, max_rows: int):
        if type(max_rows) is not int or max_rows < 1:
            raise ValueError("invalid maintenance batch size")
        self._limit = min(max_rows, MAX_BATCH_ROWS)
        self._rows = self._limit
        self._clear = 0
        self._fast = False
        self._verified_fast = False
        self._contended = False
        self._busy_commits = 0
        self._queue_excess = 0.0
        self._slow_pair = False

    def choose(self, contended: bool) -> int:
        """本人锁到手后调用一次。信号只影响扫描长度，不允许绕开锁或跳过来源。"""
        self._clear = 0 if contended else self._clear + 1
        self._contended = contended
        if not contended:
            self._busy_commits = 0
            self._queue_excess = 0.0
        if self._fast or self._clear >= 2:
            self._rows = min(self._limit, self._rows * 2)
            self._clear = 0
        elif contended:
            # 前两段让在线问答尽快拿回锁。仅当连续争用且排队占主导时
            # 折中到两页；不直接回到四页，避免一次维护长时间堵住本人。
            pages = 2 if self._busy_commits >= 2 and self._queue_excess > 0 and not self._slow_pair else 1
            self._rows = min(self._limit, pages * _PAGE_ROWS)
        return self._rows

    def window_limit(self, base: int) -> int:
        """上一批全部命中且足够快才允许试探两倍窗口；仓储还要复核本批。

        不改变普通档位，遇冷可以立即按原档回退。调用方主动压低的扫描上限
        不可被热窗绕过。上一批过慢时即使每行便宜，也先恢复常规事务长度。
        """
        return HOT_WINDOW_ROWS if self._verified_fast and self._limit == MAX_BATCH_ROWS else base

    def committed(
        self, rows: int, held_seconds: float, *, wait_seconds: float = 0.0, verified: bool = False
    ) -> None:
        """只反馈成功提交的非空段。排队不算处理成本，仅用于连续争用时判断进度。"""
        if rows < 1 or not all(isfinite(s) and s >= 0 for s in (held_seconds, wait_seconds)):
            raise ValueError("invalid maintenance feedback")
        self._fast = held_seconds <= rows * _FAST_SECONDS_PER_ROW
        self._verified_fast = verified and self._fast and held_seconds <= _HOT_SECONDS
        # 首次维护要逐行核验原文。若连续争用下的双页冷批已经超过持锁目标，
        # 下一个仍有争用的慢批只处理一页；该页成功提交后重新按累计排队成本
        # 决定是否回到双页，避免把后台长期压在最小批。无等待和热窗沿用原策略。
        self._slow_pair = (
            COLD_RELIEF
            and self._contended
            and not verified
            and rows == 2 * _PAGE_ROWS
            and held_seconds > _HOT_SECONDS
        )
        if self._contended:
            self._busy_commits += 1
            self._queue_excess += wait_seconds - held_seconds
