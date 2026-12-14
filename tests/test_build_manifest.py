"""build_manifest 单元测试：写入/校验回环、损坏检出、缺文件、缺清单、
非 git 目录兜底；目录型（向量库）与单文件型（SQLite/entities）两种布局。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from rag_agent.build_manifest import (
    MANIFEST_NAME, main, sidecar_path, verify_manifest, write_file_manifest,
    write_manifest,
)


def _make_store(tmp_path: Path) -> Path:
    """造一个最小向量库目录（两个假索引文件）。"""
    store = tmp_path / "vectorstore"
    store.mkdir()
    (store / "index.faiss").write_bytes(b"fake-faiss-index" * 1024)
    (store / "index.pkl").write_bytes(b"fake-pickle" * 512)
    return store


def _write(store: Path, repo_root: Path) -> Path:
    return write_manifest(
        "hollow_knight", store,
        model_name="test-model",
        stats={"docs_en": 10, "docs_zh": 3, "chunks": 42, "vectors": 42},
        chunking={"chunk_size": 800, "chunk_overlap": 160, "title_prepended": True},
        repo_root=repo_root,
    )


def test_write_then_verify_roundtrip(tmp_path):
    store = _make_store(tmp_path)
    manifest_path = _write(store, tmp_path)

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["game"] == "hollow_knight"
    assert manifest["kind"] == "vectorstore"
    assert manifest["embedding_model"] == "test-model"
    assert manifest["stats"]["vectors"] == 42
    # builder 必带 fastembed 版本键（0.5.1 CLS / 0.8.0 mean 向量不同源，
    # 版本是语义空间身份的一部分）；未安装时为 None 而不是缺键
    assert "fastembed" in manifest["builder"]
    # 两个产物文件都带 size + sha256
    assert set(manifest["files"]) == {"index.faiss", "index.pkl"}
    for info in manifest["files"].values():
        assert info["size"] > 0
        assert len(info["sha256"]) == 64

    assert verify_manifest(store) == []


def test_verify_detects_corruption(tmp_path):
    store = _make_store(tmp_path)
    _write(store, tmp_path)
    # 模拟 scp 传坏：同长度改内容
    p = store / "index.faiss"
    data = bytearray(p.read_bytes())
    data[0] ^= 0xFF
    p.write_bytes(bytes(data))

    problems = verify_manifest(store)
    assert len(problems) == 1
    assert "index.faiss" in problems[0]
    assert "sha256" in problems[0]


def test_verify_detects_size_mismatch(tmp_path):
    store = _make_store(tmp_path)
    _write(store, tmp_path)
    with open(store / "index.pkl", "ab") as f:
        f.write(b"trailing-garbage")

    problems = verify_manifest(store)
    assert len(problems) == 1
    assert "大小不符" in problems[0]


def test_verify_detects_missing_file(tmp_path):
    store = _make_store(tmp_path)
    _write(store, tmp_path)
    (store / "index.faiss").unlink()

    problems = verify_manifest(store)
    assert len(problems) == 1
    assert "文件缺失" in problems[0]


def test_verify_without_manifest(tmp_path):
    store = _make_store(tmp_path)
    problems = verify_manifest(store)
    assert len(problems) == 1
    assert "缺少" in problems[0]


def test_write_outside_git_repo_does_not_crash(tmp_path):
    """tmp 目录不是 git 仓库：git 字段为空值而不是抛异常。"""
    store = _make_store(tmp_path)
    manifest_path = _write(store, tmp_path)
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["git"] == {"commit": None, "describe": None}
    assert verify_manifest(store) == []


def test_cli_verify_ok_and_fail(tmp_path, capsys):
    store = _make_store(tmp_path)
    _write(store, tmp_path)
    assert main(["verify", str(store)]) == 0

    (store / "index.pkl").unlink()
    assert main(["verify", str(store)]) == 1
    out = capsys.readouterr().out
    assert "index.pkl" in out


def test_cli_show(tmp_path, capsys):
    store = _make_store(tmp_path)
    _write(store, tmp_path)
    assert main(["show", str(store)]) == 0
    out = capsys.readouterr().out
    assert "hollow_knight" in out
    assert "test-model" in out


def test_cli_usage_error(capsys):
    assert main(["bogus"]) == 2


# ══════ 单文件型产物（SQLite / entities.txt / entities_vec.npz）══════

def _make_db_file(tmp_path: Path) -> Path:
    db = tmp_path / "hk_data.db"
    db.write_bytes(b"fake-sqlite" * 2048)
    return db


def test_file_manifest_roundtrip(tmp_path):
    db = _make_db_file(tmp_path)
    manifest_path = write_file_manifest(
        "hollow_knight", db, kind="sqlite",
        stats={"tables": 5, "rows": 1234}, repo_root=tmp_path,
    )
    # sidecar 布局：<产物名>.manifest.json，与产物同目录
    assert manifest_path == db.with_name("hk_data.db.manifest.json")
    assert sidecar_path(db) == manifest_path

    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["kind"] == "sqlite"
    assert manifest["stats"]["rows"] == 1234
    assert set(manifest["files"]) == {"hk_data.db"}

    # 校验入口传产物文件本身（部署侧的姿势）
    assert verify_manifest(db) == []


def test_file_manifest_embedding_model_recorded(tmp_path):
    """entities_vec 依赖 embedding 模型（换模型必须重导），模型名必须进清单。"""
    npz = tmp_path / "entities_vec.npz"
    npz.write_bytes(b"fake-npz" * 1024)
    manifest_path = write_file_manifest(
        "global", npz, kind="entities_vec",
        stats={"terms": 100}, embedding_model="test-model", repo_root=tmp_path,
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    assert manifest["embedding_model"] == "test-model"


def test_file_manifest_detects_corruption(tmp_path):
    db = _make_db_file(tmp_path)
    write_file_manifest("hollow_knight", db, kind="sqlite", repo_root=tmp_path)
    data = bytearray(db.read_bytes())
    data[-1] ^= 0xFF
    db.write_bytes(bytes(data))

    problems = verify_manifest(db)
    assert len(problems) == 1
    assert "sha256" in problems[0]


def test_file_manifest_missing_sidecar(tmp_path):
    db = _make_db_file(tmp_path)
    problems = verify_manifest(db)
    assert len(problems) == 1
    assert "缺少清单" in problems[0]


def test_file_manifest_stale_after_rebuild_without_manifest(tmp_path):
    """旧清单残留 + 新产物无清单：size 对不上必须报出来（部署侧会 rm 残留，
    这里是verify 本身的防线）。"""
    db = _make_db_file(tmp_path)
    write_file_manifest("hollow_knight", db, kind="sqlite", repo_root=tmp_path)
    db.write_bytes(b"completely-new-db" * 1024)

    problems = verify_manifest(db)
    assert len(problems) == 1
    assert "大小不符" in problems[0]


def test_cli_on_file_target(tmp_path, capsys):
    db = _make_db_file(tmp_path)
    write_file_manifest("hollow_knight", db, kind="sqlite",
                        stats={"tables": 5, "rows": 1234}, repo_root=tmp_path)
    assert main(["verify", str(db)]) == 0
    assert main(["show", str(db)]) == 0
    out = capsys.readouterr().out
    assert "sqlite" in out
    assert "hk_data.db" in out
