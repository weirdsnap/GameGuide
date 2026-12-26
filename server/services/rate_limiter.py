from collections import defaultdict
import time

# ====== 速率限制 ======
class RateLimiter:
    def __init__(self):
        self.minute_buckets: dict[str, list[float]] = defaultdict(list)
        self.day_counts: dict[str, int] = defaultdict(int)
        self.day_reset = time.time()

    def check(self, ip: str, config: dict) -> tuple[bool, str]:
        now = time.time()
        if now - self.day_reset > 86400:
            self.day_counts.clear()
            self.day_reset = now

        bucket = self.minute_buckets.get(ip, [])
        cutoff = now - 60
        self.minute_buckets[ip] = [t for t in bucket if t > cutoff]

        if len(self.minute_buckets[ip]) >= config["rate_limit_per_min"]:
            return False, f"请求过于频繁，每分钟限 {config['rate_limit_per_min']} 次"

        if self.day_counts[ip] >= config["rate_limit_per_day"]:
            return False, f"已达每日请求上限 ({config['rate_limit_per_day']})"

        return True, ""

    def record(self, ip: str):
        self.minute_buckets[ip].append(time.time())
        self.day_counts[ip] += 1