"""构建清单（manifest）— 构建产物的「身份证 + 质检单」。

每次构建给产物落一份清单，回答三个问题：
  - 这是什么：游戏、产物类型、文档/分块/向量/行数等数量；
  - 谁建的：代码 commit（含 dirty 标记）、embedding 模型（如涉及）、
    切分参数、构建时间与构建机；
  - 怎么验证：产物文件的 size + sha256。

两类产物，两种布局：
  - 目录型（vectorstore）：清单是目录里的 manifest.json，
    哈希 index.faiss / index.pkl 两个文件；
  - 单文件型（SQLite、entities.txt、entities_vec.npz）：清单是产物旁的
    <文件名>.manifest.json（sidecar），哈希产物本身。

部署侧（vectorstores.sh）在原子切换前调 verify_manifest 校验 incoming
产物：文件缺失 / 大小不符 / 哈希不符一律拒绝切换，scp 传坏或传混版本
不会上线。

本模块只用标准库：校验跑在服务器上（2 核小机，不装项目依赖），
通过 `sys.path.insert(0, "<repo>/src")` 后直接 import 使用。

命令行：
  python3 -m rag_agent.build_manifest verify <目录|文件>   # 校验，有问题退出码 1
  python3 -m rag_agent.build_manifest show <目录|文件>     # 打印清单摘要
"""

import hashlib
import json
import platform
import subprocess
import sys
from datetime import datetime, timezone
from importlib import metadata as importlib_metadata
from pathlib import Path

SCHEMA_VERSION = 1
MANIFEST_NAME = "manifest.json"
# 单文件产物的 sidecar 后缀：<产物名>.manifest.json
SIDECAR_SUFFIX = ".manifest.json"

# 目录型产物校验时实际核对哈希的文件（FAISS save_local 的产物）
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


def _file_entry(path: Path) -> dict:
    return {"size": path.stat().st_size, "sha256": _sha256(path)}


def _fastembed_version() -> str | None:
    """建库环境的 fastembed 版本。

    0.5.1（CLS）与 0.8.0（mean）pooling 不同，模型名相同向量也不同源——
    版本是语义空间身份的一部分，必须进清单（2026-12-14 服务器 0.8.0 /
    Mac 0.5.1 漂移导致语义路由全失效的实测教训）。未安装返回 None。
    """
    try:
        return importlib_metadata.version("fastembed")
    except importlib_metadata.PackageNotFoundError:
        return None


def _base_manifest(game_key: str, kind: str, repo_root) -> dict:
    root = Path(repo_root) if repo_root else Path(__file__).resolve().parent.parent.parent
    return {
        "schema": SCHEMA_VERSION,
        "kind": kind,
        "game": game_key,
        "built_at": datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds"),
        "builder": {
            "host": platform.node() or "unknown",
            "python": platform.python_version(),
            "fastembed": _fastembed_version(),
        },
        "git": _git_info(root),
    }


def _write_json(path: Path, manifest: dict) -> Path:
    path.write_text(json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8")
    return path


def write_manifest(game_key: str, directory, *,
                   model_name: str,
                   stats: dict,
                   chunking: dict | None = None,
                   repo_root=None) -> Path:
    """目录型产物（向量库）：在目录内写 manifest.json，返回清单路径。

    stats 至少带 chunks / vectors；docs_en、docs_zh、docs_struct 有就传。
    chunking 记录切分参数（chunk_size/overlap/是否前置标题），检索质量
    回归排查时第一眼就看它和 embedding 模型。
    """
    directory = Path(directory)
    manifest = _base_manifest(game_key, "vectorstore", repo_root)
    manifest["embedding_model"] = model_name
    manifest["chunking"] = chunking or {}
    manifest["stats"] = dict(stats)
    manifest["files"] = {
        name: _file_entry(directory / name)
        for name in HASHED_FILES if (directory / name).is_file()
    }
    return _write_json(directory / MANIFEST_NAME, manifest)


def write_file_manifest(game_key: str, file_path, *,
                        kind: str,
                        stats: dict | None = None,
                        embedding_model: str | None = None,
                        repo_root=None) -> Path:
    """单文件产物（SQLite / entities.txt / entities_vec.npz）：
    在产物旁写 <文件名>.manifest.json，返回清单路径。

    kind 取值约定："sqlite" / "entities" / "entities_vec"。
    entities_vec 依赖 embedding 模型（换模型必须重导），必须传 embedding_model。
    """
    file_path = Path(file_path)
    manifest = _base_manifest(game_key, kind, repo_root)
    if embedding_model:
        manifest["embedding_model"] = embedding_model
    manifest["stats"] = dict(stats or {})
    manifest["files"] = {file_path.name: _file_entry(file_path)}
    return _write_json(file_path.with_name(file_path.name + SIDECAR_SUFFIX),
                       manifest)


def sidecar_path(file_path) -> Path:
    """单文件产物对应的清单路径（<文件名>.manifest.json）。"""
    file_path = Path(file_path)
    return file_path.with_name(file_path.name + SIDECAR_SUFFIX)


def verify_manifest(target) -> list[str]:
    """校验产物与清单一致。target 可以是目录（向量库）或产物文件本身
    （SQLite/entities 等，清单取其旁 sidecar）。返回问题列表，空列表 = 通过。"""
    target = Path(target)
    if target.is_dir():
        manifest_path = target / MANIFEST_NAME
        base = target
    else:
        manifest_path = sidecar_path(target)
        base = target.parent
    if not manifest_path.is_file():
        return [f"缺少清单 {manifest_path.name}（旧版构建产物，无法校验来源与完整性）"]
    try:
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    except (OSError, ValueError) as e:
        return [f"{manifest_path.name} 解析失败: {e}"]

    files = manifest.get("files")
    if not isinstance(files, dict) or not files:
        return [f"{manifest_path.name} 缺少 files 段"]

    problems = []
    for name, expect in files.items():
        p = base / name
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


def _load_manifest(target: Path):
    manifest_path = (target / MANIFEST_NAME) if target.is_dir() else sidecar_path(target)
    if not manifest_path.is_file():
        return None
    return json.loads(manifest_path.read_text(encoding="utf-8"))


def _summary(manifest: dict) -> str:
    git = manifest.get("git") or {}
    builder = manifest.get("builder") or {}
    stats = manifest.get("stats") or {}
    lines = [
        f"kind={manifest.get('kind')} game={manifest.get('game')} "
        f"built_at={manifest.get('built_at')}",
        f"  git={git.get('describe') or git.get('commit') or 'unknown'}",
        f"  builder={builder.get('host')} py{builder.get('python')} "
        f"fastembed={builder.get('fastembed') or 'unknown'}",
    ]
    if manifest.get("embedding_model"):
        lines.append(f"  model={manifest['embedding_model']}")
    lines.append(f"  stats={json.dumps(stats, ensure_ascii=False)}")
    lines.append(f"  files={list((manifest.get('files') or {}).keys())}")
    return "\n".join(lines)


def main(argv=None) -> int:
    args = list(sys.argv[1:] if argv is None else argv)
    if len(args) != 2 or args[0] not in ("verify", "show"):
        print(__doc__)
        return 2
    cmd, target = args
    if cmd == "show":
        manifest = _load_manifest(Path(target))
        if manifest is None:
            print("❌ 缺少清单")
            return 1
        print(_summary(manifest))
        return 0
    problems = verify_manifest(target)
    if problems:
        for p in problems:
            print(f"❌ {p}")
        return 1
    print("✅ manifest 校验通过")
    return 0


if __name__ == "__main__":
    sys.exit(main())
