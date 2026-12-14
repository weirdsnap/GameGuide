"""build_manifest 单元测试：写入/校验回环、损坏检出、缺文件、缺清单、非 git 目录兜底。"""

import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "src"))

from rag_agent.build_manifest import (
    MANIFEST_NAME, main, verify_manifest, write_manifest,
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
    assert manifest["embedding_model"] == "test-model"
    assert manifest["stats"]["vectors"] == 42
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
