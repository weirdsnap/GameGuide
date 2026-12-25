import subprocess

def app_version(project_root, config_version) -> str:
    """当前代码版本：优先 git describe（提交/标签），取不到再退回配置。

    以前 /api/status 里写死 "beta5"，项目早就 beta6 了，健康检查据此判断会误判。
    """
    try:
        out = subprocess.run(
            ["git", "-C", str(project_root), "describe", "--tags", "--always", "--dirty"],
            capture_output=True, text=True, timeout=3,
        )
        if out.returncode == 0 and out.stdout.strip():
            return out.stdout.strip()
    except Exception:
        pass
    return str(config_version or "unknown")