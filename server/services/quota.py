import json
import os
import threading
import time
from pathlib import Path

# ====== 全局每日额度 ======
class DailyQuota:
    """全局每日提问额度，跨 IP / 跨会话共享，文件持久化（重启不清零）。

    - 日期按本地时区切日（凌晨自然重置）
    - 写文件用临时文件 + os.replace 原子替换，避免写一半崩溃留下坏文件
    - threading.Lock 保证同一进程内多协程/多线程下计数不丢
    """

    def __init__(self, path: Path, limit: int = 100, clock=time.time):
        self._path = Path(path)  # 持久化文件路径
        self._limit = limit  # 每日上限
        self._clock = clock  # 时钟源
        self._lock = threading.Lock()  # 创建线程锁
        self._state = self._load()  # 从磁盘加载已有状态

    @staticmethod
    def _day_key(ts: float) -> str:
        """时间戳格式化为 "YYYY-MM-DD" 的本地时区日期串"""
        return time.strftime("%Y-%m-%d", time.localtime(ts))

    def _load(self) -> dict:
        """从 quota 文件读取"""
        try:
            data = json.loads(self._path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and "date" in data and isinstance(data.get("count"), int):
                return {"date": data["date"], "count": data["count"]}
        except (OSError, ValueError):
            pass
        # 首次运行 / 文件损坏 / 格式不对 → 从头计数，不因坏文件把服务拖挂
        return {"date": self._day_key(self._clock()), "count": 0}

    def _save(self):
        """当前状态写盘"""
        self._path.parent.mkdir(parents=True, exist_ok=True)
        tmp = self._path.with_name(self._path.name + ".tmp")
        tmp.write_text(json.dumps(self._state, ensure_ascii=False), encoding="utf-8")
        os.replace(tmp, self._path)  # 原子替换

    def _roll(self):
        """跨天检查"""
        today = self._day_key(self._clock())
        if self._state.get("date") != today:
            self._state = {"date": today, "count": 0}

    def status(self) -> dict:
        """查询额度状态"""
        with self._lock:
            self._roll()
            return {
                "date": self._state["date"],
                "used": self._state["count"],
                "limit": self._limit,
                "remaining": max(0, self._limit - self._state["count"]),
            }

    def consume(self) -> tuple[bool, dict]:
        """占用一次额度。返回 (是否允许, 最新状态)；超限时不计数。"""
        with self._lock:
            self._roll()
            if self._state["count"] >= self._limit:
                return False, self.status_unlocked()
            self._state["count"] += 1
            self._save()
            return True, self.status_unlocked()

    def refund(self, n: int = 1) -> dict:
        """退回额度。菜单轮 / 未识别游戏 / 失败轮不该计费（这些问题没调 LLM）。"""
        with self._lock:
            self._roll()
            self._state["count"] = max(0, self._state["count"] - n)
            self._save()
            return self.status_unlocked()

    def status_unlocked(self) -> dict:
        """已持锁时的 status（避免重复获取不可重入的 Lock）。"""
        return {
            "date": self._state["date"],
            "used": self._state["count"],
            "limit": self._limit,
            "remaining": max(0, self._limit - self._state["count"]),
        }



