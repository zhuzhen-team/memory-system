#!/usr/bin/env python3
"""Cross-platform Claude Code SessionEnd hook for memoryd.

Reads the SessionEnd JSON payload from stdin and pipes it to
``memoryd capture`` (which parses transcript_path/session_id/cwd out of the
payload and writes a session memory). This mirrors session-end.sh.

NOTE: ``memoryd capture`` takes the payload on **stdin** and only accepts
``--source``; it has no ``--client`` / ``--transcript`` flags (passing them
makes argparse exit 2 and capture nothing).
"""
from __future__ import annotations

import shutil
import subprocess
import sys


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
    memoryd_bin = shutil.which("memoryd") or "memoryd"
    if payload.strip():
        cmd = [memoryd_bin, "capture", "--source", "claude-code"]
        try:
            subprocess.run(cmd, input=payload, text=True, check=False, timeout=30)
        except Exception:
            pass
    # After capture completes, opportunistically fork a sync export. The --auto
    # flag means memoryd itself decides whether to run based on config.
    _fork_sync_export(memoryd_bin)
    return 0


if __name__ == "__main__":
    sys.exit(main())
