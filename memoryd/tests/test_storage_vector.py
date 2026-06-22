"""Vector auto-index wiring on the write path.

Uses a fake deterministic embedder + Milvus Lite (no model download) so the
save→index→delete round-trip is verifiable offline.
"""
from __future__ import annotations

import hashlib
import math
import sys
from datetime import datetime, timezone
from pathlib import Path

import pytest

from memoryd.schema import Frontmatter, SessionMemory
from memoryd.storage import save_session


pytestmark = pytest.mark.skipif(
    sys.platform == "win32", reason="milvus-lite unavailable on win32"
)
try:
    import pymilvus  # noqa: F401
except Exception:  # pragma: no cover
    pytestmark = pytest.mark.skip(reason="pymilvus not installed")


class _FakeEmbedder:
    dim = 32
    model_name = "fake-embedder"

    async def embed_text(self, text: str) -> list[float]:
        return self._encode(text)

    async def embed_batch(self, texts: list[str]) -> list[list[float]]:
        return [self._encode(t) for t in texts]

    def _encode(self, text: str) -> list[float]:
        h = hashlib.sha256(text.encode()).digest()
        raw = (h * ((self.dim // len(h)) + 1))[: self.dim]
        floats = [(b - 128) / 128.0 for b in raw]
        norm = math.sqrt(sum(f * f for f in floats)) or 1.0
        return [f / norm for f in floats]


def _mem(scope: str = "scope_vec_1", slug: str = "vec-mem-1") -> SessionMemory:
    return SessionMemory(
        frontmatter=Frontmatter(
            title="向量测试", slug=slug, type="decision", scope_hash=scope,
            source="test", created_at=datetime.now(timezone.utc),
        ),
        body="## 摘要\n这是一段会被切块并嵌入到向量索引的正文内容。\n",
    )


def _enable_vector(monkeypatch, provider: str = "fake") -> None:
    import types
    cfg = types.SimpleNamespace(vector=types.SimpleNamespace(auto_index=True, provider=provider))
    monkeypatch.setattr("memoryd.config.load_config", lambda: cfg)


def _count(scope: str) -> int:
    from memoryd.search.vector import VectorStore, _db_path
    store = VectorStore(_db_path(), _FakeEmbedder())
    try:
        return store.count(scope)
    finally:
        store.close()


def test_save_indexes_vectors_when_enabled(memory_root: Path, monkeypatch) -> None:
    monkeypatch.setenv("MEMORYD_DATA_ROOT", str(memory_root))
    _enable_vector(monkeypatch)
    monkeypatch.setattr("memoryd.embeddings.get_embedder", lambda *a, **k: _FakeEmbedder())
    mem = _mem()
    save_session(memory_root, mem)
    assert _count(mem.frontmatter.scope_hash) > 0


def test_save_skips_vectors_by_default(memory_root: Path, monkeypatch) -> None:
    """auto_index defaults off → the write path never even constructs an
    embedder (so it never triggers the ~1GB onnx download)."""
    monkeypatch.setenv("MEMORYD_DATA_ROOT", str(memory_root))
    monkeypatch.setenv("MEMORYD_CONFIG_HOME", str(memory_root / "cfg"))  # no config → defaults
    called = {"n": 0}

    def spy(*a, **k):
        called["n"] += 1
        return _FakeEmbedder()

    monkeypatch.setattr("memoryd.embeddings.get_embedder", spy)
    save_session(memory_root, _mem(slug="vec-mem-2"))
    assert called["n"] == 0


def test_save_succeeds_when_vector_index_fails(memory_root: Path, monkeypatch) -> None:
    """Vector indexing is best-effort — a failing embedder must not break the
    source-of-truth markdown write."""
    monkeypatch.setenv("MEMORYD_DATA_ROOT", str(memory_root))
    _enable_vector(monkeypatch)

    def boom(*a, **k):
        raise RuntimeError("embedder unavailable")

    monkeypatch.setattr("memoryd.embeddings.get_embedder", boom)
    path = save_session(memory_root, _mem(slug="vec-mem-3"))
    assert path.exists()


def test_save_does_not_hang_on_blocking_embedder(memory_root: Path, monkeypatch) -> None:
    """A hanging embedder must not stall the save beyond index_timeout_sec — the
    markdown is already written; indexing continues (or dies) in the background."""
    import time
    import types

    monkeypatch.setenv("MEMORYD_DATA_ROOT", str(memory_root))
    cfg = types.SimpleNamespace(
        vector=types.SimpleNamespace(auto_index=True, provider="fake", index_timeout_sec=0.3)
    )
    monkeypatch.setattr("memoryd.config.load_config", lambda: cfg)

    class _Blocking(_FakeEmbedder):
        async def embed_batch(self, texts):
            time.sleep(5)  # simulate a hanging network-backed embedder
            return await super().embed_batch(texts)

    monkeypatch.setattr("memoryd.embeddings.get_embedder", lambda *a, **k: _Blocking())
    t0 = time.monotonic()
    path = save_session(memory_root, _mem(slug="block-1"))
    elapsed = time.monotonic() - t0
    assert path.exists()           # canonical write succeeded
    assert elapsed < 3.0           # bounded by the 0.3s cap, not the 5s sleep


def test_delete_removes_vectors_when_enabled(memory_root: Path, monkeypatch) -> None:
    import asyncio
    from memoryd.mcp_tools import memory as memory_tools

    monkeypatch.setenv("MEMORYD_DATA_ROOT", str(memory_root))
    _enable_vector(monkeypatch)
    monkeypatch.setattr("memoryd.embeddings.get_embedder", lambda *a, **k: _FakeEmbedder())
    mem = _mem(slug="vec-mem-4")
    save_session(memory_root, mem)
    assert _count(mem.frontmatter.scope_hash) > 0
    out = asyncio.run(memory_tools.delete("vec-mem-4"))
    assert out["ok"] is True
    assert _count(mem.frontmatter.scope_hash) == 0
