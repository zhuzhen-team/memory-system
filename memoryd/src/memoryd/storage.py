"""Markdown file storage for memory entries.

Plan 1: `save_session` writes to `<root>/scopes/<hash>/sessions/<slug>.md`.
Plan 3: `save_memory` is the generic helper that routes any of the 6 types
        to its own subdirectory (decisions/ preferences/ facts/ playbooks/
        warnings/ — sessions/ stays where Plan 1 put it). save_session is
        kept as backwards-compat shim → save_memory.

Both helpers also call Index.index_memory so the SQLite index stays in
sync with disk. Index opens lazily and is closed per call.
"""
from __future__ import annotations

import os
import re
from pathlib import Path

from .index import open_index
from .schema import SessionMemory


def _atomic_write_bytes(path: Path, data: bytes) -> None:
    """Write ``data`` to ``path`` atomically (tmp in same dir + os.replace).

    The markdown/.enc file is the single source of truth; a plain ``write_*``
    truncates-then-writes, so a crash mid-write corrupts it. os.replace is
    atomic on the same filesystem. The tmp is cleaned up on any failure.
    """
    tmp = path.parent / (path.name + ".tmp")
    try:
        tmp.write_bytes(data)
        os.replace(tmp, path)
    except BaseException:
        tmp.unlink(missing_ok=True)
        raise


def _atomic_write_text(path: Path, text: str) -> None:
    _atomic_write_bytes(path, text.encode("utf-8"))


_TYPE_TO_DIR = {
    "session": "sessions",
    "decision": "decisions",
    "preference": "preferences",
    "fact": "facts",
    "playbook": "playbooks",
    "warning": "warnings",
}


_SAFE_SLUG = re.compile(r"^[A-Za-z0-9._-]+$")


def _validate_slug(slug: str) -> None:
    if not _SAFE_SLUG.match(slug):
        raise ValueError(f"unsafe slug: {slug!r}")
    if ".." in slug:
        raise ValueError(f"slug contains ..: {slug!r}")


def _type_dir(root: Path, scope_hash: str, type_: str) -> Path:
    subdir = _TYPE_TO_DIR.get(type_)
    if subdir is None:
        raise ValueError(f"unknown memory type: {type_!r}")
    return root / "scopes" / scope_hash / subdir


def save_memory(root: Path, mem: SessionMemory) -> Path:
    """Write a memory to its type-specific subdirectory and index it.

    If the scope is registered as sensitive (via sensitive_scopes table),
    the body is AES-256-GCM encrypted and written to ``<slug>.md.enc``.
    Otherwise a plain ``<slug>.md`` is written.
    """
    _validate_slug(mem.frontmatter.slug)
    target_dir = _type_dir(root, mem.frontmatter.scope_hash, mem.frontmatter.type)
    target_dir.mkdir(parents=True, exist_ok=True)

    idx = open_index(root / "index.db")
    try:
        sensitive = idx.is_scope_sensitive(mem.frontmatter.scope_hash)

        if sensitive:
            from .enc import encrypt_bytes  # lazy import – not always needed
            plaintext = mem.to_markdown().encode("utf-8")
            blob = encrypt_bytes(mem.frontmatter.scope_hash, plaintext)
            path = target_dir / f"{mem.frontmatter.slug}.md.enc"
            _atomic_write_bytes(path, blob)
        else:
            path = target_dir / f"{mem.frontmatter.slug}.md"
            _atomic_write_text(path, mem.to_markdown())

        # Update SQLite index. body_path is relative to data root for portability.
        body_rel = str(path.relative_to(root))
        idx.index_memory(mem, body_path=body_rel)
        if sensitive:
            idx.conn.execute(
                "UPDATE memories SET scope_sensitive = 1 WHERE slug = ?",
                (mem.frontmatter.slug,),
            )
            idx.conn.commit()
    finally:
        idx.close()
    # Best-effort: refresh the vector shadow index (no-op unless enabled).
    _maybe_index_vectors(mem)
    return path


def save_session(root: Path, session: SessionMemory) -> Path:
    """Plan 1 entry; now routes through save_memory."""
    return save_memory(root, session)


def _vector_cfg():
    """Return the ``[vector]`` config (or None), swallowing any config error."""
    try:
        from .config import load_config
        vcfg = getattr(load_config(), "vector", None)
        if vcfg and getattr(vcfg, "auto_index", False):
            return vcfg
    except Exception:
        pass
    return None


def _index_vectors_blocking(mem: SessionMemory, vcfg) -> None:
    """Chunk → embed → upsert. Runs in a daemon thread (see
    :func:`_maybe_index_vectors`) so a hanging embedder cannot stall the save.
    Never raises."""
    try:
        from .chunking import chunk_markdown
        from .embeddings import get_embedder
        from .search.vector import VectorStore, _db_path

        chunks = chunk_markdown(mem.body, source=mem.frontmatter.slug)
        if not chunks:
            return
        scope = mem.frontmatter.scope_hash
        slug = mem.frontmatter.slug
        store = VectorStore(_db_path(), get_embedder(getattr(vcfg, "provider", "onnx-bge-m3")))
        try:
            # Replace semantics: clear any stale chunks (handles updates) then
            # upsert the current ones.
            try:
                store.delete_memory(scope, slug)
            except Exception:
                pass
            store.upsert_chunks(
                scope,
                slug,
                [
                    {
                        "text": c.content,
                        "chunk_idx": i,
                        "metadata": {
                            "heading": c.heading,
                            "start_line": c.start_line,
                            "end_line": c.end_line,
                            "source": c.source,
                        },
                    }
                    for i, c in enumerate(chunks)
                ],
            )
        finally:
            store.close()
    except Exception:
        import logging
        logging.getLogger("memoryd.storage").debug(
            "vector auto-index skipped for %s", mem.frontmatter.slug, exc_info=True
        )


def _maybe_index_vectors(mem: SessionMemory) -> None:
    """Best-effort: (re)populate the Milvus vector shadow index for ``mem`` when
    ``[vector] auto_index`` is enabled.

    NEVER raises and NEVER blocks the source-of-truth write beyond
    ``[vector] index_timeout_sec``: the chunk→embed→upsert runs in a daemon
    thread, and the save proceeds once it finishes OR the cap elapses (a hung
    network embedder then keeps indexing in the background). Disabled by default
    so the write path doesn't construct the (heavy, ~1GB) default embedder.
    """
    vcfg = _vector_cfg()
    if vcfg is None:
        return
    import threading

    t = threading.Thread(
        target=_index_vectors_blocking, args=(mem, vcfg), daemon=True
    )
    t.start()
    timeout = float(getattr(vcfg, "index_timeout_sec", 60.0) or 60.0)
    t.join(timeout)
    if t.is_alive():
        import logging
        logging.getLogger("memoryd.storage").warning(
            "vector auto-index exceeded %.0fs for %s; save continues, indexing "
            "in background", timeout, mem.frontmatter.slug,
        )


def maybe_delete_vectors(scope_hash: str, slug: str) -> None:
    """Best-effort removal of a memory's chunks from the vector shadow index.

    No-op unless ``[vector] auto_index`` is on. Never raises.
    """
    vcfg = _vector_cfg()
    if vcfg is None:
        return
    try:
        from .embeddings import get_embedder
        from .search.vector import VectorStore, _db_path

        store = VectorStore(_db_path(), get_embedder(getattr(vcfg, "provider", "onnx-bge-m3")))
        try:
            store.delete_memory(scope_hash, slug)
        finally:
            store.close()
    except Exception:
        import logging
        logging.getLogger("memoryd.storage").debug(
            "vector delete skipped for %s", slug, exc_info=True
        )


def _find_index_db(path: Path, max_parents: int = 4) -> Path | None:
    """Walk up from *path* and return the first index.db found, or None."""
    cur = path.resolve()
    for _ in range(max_parents + 1):
        candidate = cur / "index.db"
        if candidate.exists():
            return candidate
        if cur.parent == cur:
            break
        cur = cur.parent
    return None


def load_session(path: Path, *, memory_root: Path | None = None) -> SessionMemory:
    """Load a SessionMemory from *path*.

    If the file ends in ``.md.enc``, it is decrypted transparently using the
    scope_hash looked up from the SQLite index.  The index is found either via
    *memory_root* (when provided) or by walking up the directory tree to locate
    ``index.db``.
    """
    path = Path(path)
    if path.name.endswith(".md.enc"):
        from .enc import decrypt_bytes  # lazy import

        # Locate the index DB.
        if memory_root is not None:
            db_path = memory_root / "index.db"
        else:
            db_path = _find_index_db(path.parent)
        if db_path is None or not db_path.exists():
            raise FileNotFoundError(f"Cannot locate index.db for encrypted file {path}")

        idx = open_index(db_path)
        try:
            row = idx.conn.execute(
                "SELECT scope_hash FROM memories WHERE body_path LIKE ?",
                (f"%{path.name}",),
            ).fetchone()
        finally:
            idx.close()

        if row is None:
            raise FileNotFoundError(f"No SQLite index row for {path}")
        plaintext = decrypt_bytes(row[0], path.read_bytes()).decode("utf-8")
        return SessionMemory.from_markdown(plaintext)

    text = path.read_text(encoding="utf-8")
    return SessionMemory.from_markdown(text)


def list_sessions(root: Path, scope_hash: str) -> list[Path]:
    """List session `.md` files for a scope (Plan 1 API kept verbatim)."""
    scope_dir = root / "scopes" / scope_hash / "sessions"
    if not scope_dir.exists():
        return []
    return sorted(scope_dir.glob("*.md"))


def list_by_type(root: Path, scope_hash: str, type_: str) -> list[Path]:
    """List `.md` files of any single type for a scope."""
    d = _type_dir(root, scope_hash, type_)
    if not d.exists():
        return []
    return sorted(d.glob("*.md"))


# Backwards-compat: callers in mirror_codex.py / mirror_openclaw.py use
# this private helper to find scope dirs; keep export.
def _scope_dir(root: Path, scope_hash: str) -> Path:
    return root / "scopes" / scope_hash / "sessions"


# Backwards-compat alias used by search.py (Plan 1 name).
def _sessions_dir(root: Path, scope_hash: str) -> Path:
    return root / "scopes" / scope_hash / "sessions"
