"""构建清单（manifest）— 向量库等构建产物的「身份证 + 质检单」。

每次构建在产物目录里落一份 manifest.json，回答三个问题：
  - 这是什么：游戏、产物类型、文档/分块/向量数量；
  - 谁建的：代码 commit（含 dirty 标记）、embedding 模型、切分参数、
    构建时间与构建机；
  - 怎么验证：产物各文件的 size + sha256。

部署侧（vectorstores.sh）在原子切换前调 verify_manifest 校验 incoming
目录：文件缺失 / 大小不符 / 哈希不符一律拒绝切换，scp 传坏或传混版本
不会上线。

本模块只用标准库：校验跑在服务器上（2 核小机，不装项目依赖），
通过 `sys.path.insert(0, "<repo>/src")` 后直接 import 使用。

命令行：
  python3 -m rag_agent.build_manifest verify <目录>   # 校验，有问题退出码 1
  python3 -m rag_agent.build_manifest show <目录>     # 打印清单摘要
"""

import hashlib
import json
import platform
import subprocess
import sys
from datetime import datetime, timezone
from pathlib import Path

SCHEMA_VERSION = 1
MANIFEST_NAME = "manifest.json"

# 校验时实际核对哈希的文件（FAISS save_local 的产物）
HASHED_FILES = ("index.faiss", "index.pkl")


def _sha256(path: Path, _chunk: int = 1 << 20) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(_chunk), b""):
            h.update(block)
    return h.hexdigest()


def _git_info(root: Path) -> dict:
    """取构建时的代码版本。不在 git 仓库里（如测试 tmp 目录）时返回空值，不报错。"""
    def _run(*args: str) -> str | None:
        try:
            out = subprocess.run(
                ["git", "-C", str(root), *args],
                capture_output=True, text=True, timeout=5,
            )
            if out.returncode == 0 and out.stdout.strip():
                return out.stdout.strip()
        except (OSError, subprocess.SubprocessError):
            pass
        return None

    return {
        "commit": _run("rev-parse", "HEAD"),
        # describe 带 --dirty：工作区有未提交改动时产物可追溯性打折，必须留痕
        "describe": _run("describe", "--tags", "--always", "--dirty"),
    }


def write_manifest(game_key: str, directory, *,
                   model_name: str,
                   stats: dict,
                   chunking: dict | None = None,
                   repo_root=None) -> Path:
    """在产物目录写入 manifest.json，返回清单路径。

    stats 至少带 chunks / vectors；docs_en、docs_zh、docs_struct 有就传。
    chunking 记录切分参数（chunk_size/overlap/是否前置标题），检索质量
    回归排查时第一眼就看它和 embedding 模型。
    """
    directory = Path(directory)
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parent.parent.parent

    files = {}
    for name in HASHED_FILES:
        p = directory / name
        if p.is_file():
            files[name] = {"size": p.stat().st_size, "sha256": _sha256(p)}

    manifest = {
        "schema": SCHEMA_VERSION,
        "kind": "vectorstore",
        "game": game_key,
        "built_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "builder": {
            "host": platform.node() or "unknown",
            "python": platform.python_version(),
        },
        "git": _git_info(root),
        "embedding_model": model_name,
        "chunking": chunking or {},
        "stats": dict(stats),
        "files": files,
    }
    out = directory / MANIFEST_NAME
    out.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                   encoding="utf-8")
    return out


def verify_manifest(directory) -> list[str]:
    """校验目录内产物与 manifest.json 一致。返回问题列表，空列表 = 通过。"""
    directory = Path(directory)
    manifest_path = directory / MANIFEST_NAME
    if not manifest_path.is_file():
        return [f"缺少 {MANIFEST_NAME}（旧版构建产物无清单，无法校验来源与完整性）"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [f"{MANIFEST_NAME} 解析失败: {e}"]

    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        return [f"{MANIFEST_NAME} 缺少 files 段"]

    problems = []
    for name, expect in files.items():
        p = directory / name
        if not p.is_file():
            problems.append(f"{name}: 文件缺失")
            continue
        size = p.stat().st_size
        if size != expect.get("size"):
            problems.append(f"{name}: 大小不符（期望 {expect.get('size')}，实际 {size}）")
            continue  # 大小都不对就不用再算哈希了，省时间
        actual = _sha256(p)
        if actual != expect.get("sha256"):
            problems.append(f"{name}: sha256 不符（期望 {expect.get('sha256')[:12]}…，"
                            f"实际 {actual[:12]}…）")
    return problems


def _summary(manifest: dict) -> str:
    git = manifest.get("git") or {}
    stats = manifest.get("stats") or {}
    return (
        f"game={manifest.get('game')} built_at={manifest.get('built_at')}\n"
        f"  git={git.get('describe') or git.get('commit') or 'unknown'}\n"
        f"  model={manifest.get('embedding_model')}\n"
        f"  stats={json.dumps(stats, ensure_ascii=False)}\n"
        f"  files={list((manifest.get('files') or {}).keys())}"
    )


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] not in ("verify", "show"):
        print(__doc__)
        return 2
    cmd, directory = args
    if cmd == "show":
        manifest_path = Path(directory) / MANIFEST_NAME
        if not manifest_path.is_file():
            print(f"❌ 缺少 {MANIFEST_NAME}")
            return 1
        print(_summary(json.loads(manifest_path.read_text(encoding="utf-8"))))
        return 0
    problems = verify_manifest(directory)
    if problems:
        for p in problems:
            print(f"❌ {p}")
        return 1
    print("✅ manifest 校验通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
