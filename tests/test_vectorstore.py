#!/usr/bin/env python3
"""vectorstore.py 的离线契约测试。

纯函数（HTML 清理 / wiki 解析 / 切分 / 标题前置）直接测；
build_vectorstore / load_vectorstore 用 FakeEmbeddings 做离线闭环——
不联网、不加载 fastembed，验证「建出来的库能按原路径读回」这一部署契约。
"""

import sys
from pathlib import Path

import pytest
from langchain_core.documents import Document
from langchain_community.embeddings import FakeEmbeddings

from rag_agent import vectorstore
from rag_agent.vectorstore import (
    _clean_html,
    _hf_model_cached,
    build_vectorstore,
    load_beta_documents,
    load_vectorstore,
    load_wiki_documents,
    prepend_title_to_chunks,
    split_documents,
)


# ══════════════════════════════════════════════
#  _clean_html
# ══════════════════════════════════════════════

def test_clean_html_去标签():
    assert _clean_html("<p>螳螂<b>领主</b></p>") == "螳螂领主"


def test_clean_html_实体转义():
    out = _clean_html("A &amp; B &lt;tag&gt; &quot;q&quot; &#39;c&#39;")
    assert out == "A & B <tag> \"q\" 'c'"


def test_clean_html_压缩空白():
    out = _clean_html("a   b\n\n\n\nc")
    assert out == "a b\n\nc"


# ══════════════════════════════════════════════
#  prepend_title_to_chunks（建库契约：embedding 能看到标题）
# ══════════════════════════════════════════════

def test_prepend_title_标题前置():
    chunks = [Document(page_content="正文内容", metadata={"title": "影心"})]
    out = prepend_title_to_chunks(chunks)
    assert out[0].page_content.startswith("影心\n")


def test_prepend_title_已带标题不重复前置():
    chunks = [Document(page_content="影心\n正文内容", metadata={"title": "影心"})]
    prepend_title_to_chunks(chunks)
    assert chunks[0].page_content == "影心\n正文内容"


def test_prepend_title_缺标题或空metadata不报错():
    chunks = [
        Document(page_content="正文", metadata={}),
        Document(page_content="正文3", metadata={"title": "  "}),
    ]
    out = prepend_title_to_chunks(chunks)
    assert [c.page_content for c in out] == ["正文", "正文3"]


# ══════════════════════════════════════════════
#  split_documents
# ══════════════════════════════════════════════

def test_split_长文档被切开且保留metadata():
    doc = Document(page_content="段落。\n\n" * 200, metadata={"title": "长文", "language": "zh"})
    chunks = split_documents([doc], chunk_size=800, chunk_overlap=160)
    assert len(chunks) > 1
    assert all(len(c.page_content) <= 800 for c in chunks)
    assert all(c.metadata["title"] == "长文" for c in chunks)


def test_split_短文档不切():
    chunks = split_documents([Document(page_content="短文", metadata={})])
    assert len(chunks) == 1


# ══════════════════════════════════════════════
#  load_wiki_documents
# ══════════════════════════════════════════════

WIKI_SAMPLE = """文档总数：2

# 文档：螳螂领主
- 类别：BOSS
- 标识：mantis-lords
- 来源：https://example.com/mantis

镇守真菌荒地的领袖。<b>三连击</b>后接冲刺。

---

# 文档：&quot;辐光&quot;
- 类别：BOSS

被遗忘的光 &amp; 旧神。

## BOSS
共 2 篇文档
"""


def test_load_wiki_解析标题类别标识(tmp_path):
    (tmp_path / "wiki_data.md").write_text(WIKI_SAMPLE, encoding="utf-8")
    docs = load_wiki_documents(data_dir=str(tmp_path))

    assert len(docs) == 2
    mantis = docs[0]
    assert mantis.metadata["title"] == "螳螂领主"
    assert mantis.metadata["category"] == "BOSS"
    assert mantis.metadata["slug"] == "mantis-lords"
    assert "<b>" not in mantis.page_content          # HTML 已清理
    assert "三连击" in mantis.page_content


def test_load_wiki_导航标记与分隔线被剥离(tmp_path):
    (tmp_path / "wiki_data.md").write_text(WIKI_SAMPLE, encoding="utf-8")
    docs = load_wiki_documents(data_dir=str(tmp_path))
    for d in docs:
        assert "共 2 篇文档" not in d.page_content
        assert "---" not in d.page_content


def test_load_wiki_文件不存在抛错(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_wiki_documents(data_dir=str(tmp_path))


def test_load_wiki_没有文档标记返回空(tmp_path):
    (tmp_path / "wiki_data.md").write_text("只有统计行，没有文档\n", encoding="utf-8")
    assert load_wiki_documents(data_dir=str(tmp_path)) == []


# ══════════════════════════════════════════════
#  load_beta_documents
# ══════════════════════════════════════════════

def test_load_beta_jsonl解析(tmp_path):
    (tmp_path / "phase2_beta.jsonl").write_text(
        '{"_entity_key": "mantis", "title": "螳螂领主", "title_en": "Mantis Lords",'
        ' "category": "boss", "summary": "真菌荒地领袖",'
        ' "related_entities": [{"entity": "真菌荒地", "relation": "所在"}]}\n'
        "\n"  # 空行应跳过
        '{"title": "辐光"}\n',
        encoding="utf-8")
    docs = load_beta_documents(data_dir=str(tmp_path))

    assert len(docs) == 2
    assert "真菌荒地" in docs[0].page_content
    assert docs[0].metadata["entity_key"] == "mantis"
    assert docs[1].metadata["title_cn"] == "辐光"


def test_load_beta_文件不存在抛错(tmp_path):
    with pytest.raises(FileNotFoundError):
        load_beta_documents(data_dir=str(tmp_path))


# ══════════════════════════════════════════════
#  _hf_model_cached
# ══════════════════════════════════════════════

def test_hf_model_cached_缓存命中(monkeypatch, tmp_path):
    cache_dir = tmp_path / "models--sentence-transformers--paraphrase-multilingual-MiniLM-L12-v2"
    cache_dir.mkdir(parents=True)
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    assert _hf_model_cached(
        "sentence-transformers/paraphrase-multilingual-MiniLM-L12-v2") is True


def test_hf_model_cached_未缓存(monkeypatch, tmp_path):
    monkeypatch.setenv("HF_HUB_CACHE", str(tmp_path))
    assert _hf_model_cached("some/model") is False


# ══════════════════════════════════════════════
#  build / load 闭环（FakeEmbeddings，离线）
# ══════════════════════════════════════════════

@pytest.fixture
def fake_embeddings(monkeypatch):
    """get_embeddings 不联网：用确定性的 FakeEmbeddings 顶替。"""
    fake = FakeEmbeddings(size=32)
    monkeypatch.setattr(vectorstore, "get_embeddings", lambda: fake)
    vectorstore._load_vectorstore.cache_clear()
    yield fake
    vectorstore._load_vectorstore.cache_clear()


def test_build_保存后load能读回(tmp_path, fake_embeddings):
    docs = [
        Document(page_content="Mantis Lords guard the Fungal Wastes.",
                 metadata={"title": "Mantis Lords", "language": "en"}),
        Document(page_content="螳螂领主镇守真菌荒地。",
                 metadata={"title": "螳螂领主", "language": "zh"}),
    ]
    vs_dir = tmp_path / "vs"
    build_vectorstore(docs=docs, save_dir=str(vs_dir))
    assert (vs_dir / "index.faiss").exists()

    vs = load_vectorstore(save_dir=str(vs_dir))
    assert vs.index.ntotal == 2


def test_build_缺库时load抛FileNotFoundError(tmp_path, fake_embeddings):
    with pytest.raises(FileNotFoundError):
        load_vectorstore(save_dir=str(tmp_path / "vs_不存在"))


def test_load_vectorstore_带lru缓存(tmp_path, fake_embeddings):
    docs = [Document(page_content="x", metadata={"language": "en"})]
    vs_dir = tmp_path / "vs"
    build_vectorstore(docs=docs, save_dir=str(vs_dir))
    a = load_vectorstore(save_dir=str(vs_dir))
    b = load_vectorstore(save_dir=str(vs_dir))
    assert a is b                      # lru_cache：同一 save_dir 返回同一实例
