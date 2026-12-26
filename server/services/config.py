


import json
from pathlib import Path


CONFIG_FILE_NAME = "api_config.json"

DEFAULT_CONFIG = {
    "rate_limit_per_min": 20,
    "rate_limit_per_day": 600,
    "daily_quota": 100,          # 全局每日提问上限（所有 IP / 所有会话共享）
    "quota_file": "data/quota.json",
    "trusted_proxies": ["127.0.0.1", "::1"],
    "request_timeout": 120,
    "stream_timeout": 240,      # 流式整体超时：之前没设，挂起会永久占着连接
    "keepalive_s": 8,         # SSE 心跳间隔：工具阶段长时间没有事件时，定时写一个注释行
                               # （移动端 Safari / 运营商中间设备会因为「静默」把连接判死）
    "port": 8765,
    "host": "0.0.0.0",
}

def load_config(project_root: Path):
    config_file = project_root / CONFIG_FILE_NAME
    if config_file.exists():
        with open(config_file) as f:
            cfg = json.load(f)
            return {**DEFAULT_CONFIG, **cfg}
    # 首次运行自动写入默认配置
    with open(config_file, "w") as f:
        json.dump(DEFAULT_CONFIG, f, indent=2, ensure_ascii=False)
    print(f"  📝 已生成默认配置: {config_file}")
    return dict(DEFAULT_CONFIG)