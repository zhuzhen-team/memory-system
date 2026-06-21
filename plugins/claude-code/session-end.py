#!/usr/bin/env python3
"""Cross-platform Claude Code SessionEnd hook for memoryd.

Reads the SessionEnd JSON payload from stdin and pipes it to
``memoryd capture`` (which parses transcript_path/session_id/cwd out of the
payload and writes a session memory). This mirrors session-end.sh.

NOTE: ``memoryd capture`` takes the payload on **stdin** and only accepts
``--source``; it has no ``--client`` / ``--transcript`` flags (passing them
makes argparse exit 2 and capture nothing).

Binary resolution mirrors session-start.py: honor ``MEMORYD_BIN``, then the
venv default, then PATH. CC's hook process does NOT inherit a venv-activated
shell, so ``memoryd`` is usually NOT on PATH — relying on PATH alone makes the
hook silently no-op (capture nothing). Failures are logged, never raised.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from datetime import datetime
from pathlib import Path


_DATA_ROOT_ENV = "MEMORYD_DATA_ROOT"


def _log_dir() -> Path:
    root = os.environ.get(_DATA_ROOT_ENV) or str(
        Path.home() / ".local" / "share" / "memoryd"
    )
    return Path(root) / "logs"


def _log(msg: str) -> None:
    try:
        d = _log_dir()
        d.mkdir(parents=True, exist_ok=True)
        with (d / "cc-session-end.log").open("a", encoding="utf-8") as f:
            f.write(f"[{datetime.utcnow().isoformat()}Z] {msg}\n")
    except Exception:
        # Never let logging break the hook.
        pass


def _resolve_memoryd_bin() -> str | None:
    """Resolve the memoryd binary the same way session-start.py does."""
    override = os.environ.get("MEMORYD_BIN")
    if override and os.path.isfile(override) and os.access(override, os.X_OK):
        return override
    venv_guess = Path.home() / "memory-system" / "memoryd" / ".venv" / "bin" / "memoryd"
    if venv_guess.exists() and os.access(venv_guess, os.X_OK):
        return str(venv_guess)
    found = shutil.which("memoryd")
    if found:
        return found
    return None


def _fork_sync_export(memoryd_bin: str) -> None:
    """Fire-and-forget `memoryd sync export --auto`.

    --auto makes memoryd internally honor [sync] enabled +
    auto_export_on_session_end gates, so this is safe even if the user
    has not opted in (will silently no-op).
    """
    try:
        subprocess.Popen(
            [memoryd_bin, "sync", "export", "--auto"],
            stdin=subprocess.DEVNULL,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            start_new_session=True,
        )
    except Exception:
        pass


def main() -> int:
    payload = sys.stdin.read()
    bin_path = _resolve_memoryd_bin()
    if bin_path is None:
        _log("memoryd binary not found (set MEMORYD_BIN); skipping capture")
        return 0  # never block CC's exit
    if payload.strip():
        cmd = [bin_path, "capture", "--source", "claude-code"]
        try:
            r = subprocess.run(
                cmd, input=payload, text=True, capture_output=True, timeout=30
            )
            if r.returncode != 0:
                _log(f"capture rc={r.returncode}; stderr={r.stderr.strip()[:300]}")
        except Exception as exc:
            _log(f"capture raised: {exc!r}")
    # After capture, opportunistically fork a sync export. The --auto flag means
    # memoryd itself decides whether to run based on config.
    _fork_sync_export(bin_path)
    return 0


if __name__ == "__main__":
    sys.exit(main())
