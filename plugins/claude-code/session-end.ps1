# Claude Code SessionEnd hook (Windows PowerShell)
#
# Reads the SessionEnd JSON payload from stdin and pipes it to
# `memoryd capture`. Mirrors session-end.sh / session-end.py.
#
# NOTE: `memoryd capture` reads the payload on stdin and only accepts
# --source; it has no --client / --transcript flags.
#
# Binary resolution mirrors session-start.py: MEMORYD_BIN, then the venv
# default, then PATH. The hook process usually does NOT have memoryd on PATH.
$payload = [Console]::In.ReadToEnd()

$memoryd = $null
if ($env:MEMORYD_BIN -and (Test-Path $env:MEMORYD_BIN)) {
    $memoryd = $env:MEMORYD_BIN
}
if (-not $memoryd) {
    $venvGuess = Join-Path $HOME "memory-system\memoryd\.venv\Scripts\memoryd.exe"
    if (Test-Path $venvGuess) { $memoryd = $venvGuess }
}
if (-not $memoryd) {
    $cmd = Get-Command memoryd -ErrorAction SilentlyContinue
    if ($cmd) { $memoryd = $cmd.Source }
}
if (-not $memoryd) { exit 0 }  # graceful no-op; never block CC

if ($payload.Trim().Length -gt 0) {
    try {
        $payload | & $memoryd capture --source claude-code 2>&1 | Out-Null
    } catch {
        # best-effort; never block CC
    }
}

# Fork sync export --auto. memoryd internally honors [sync] enabled +
# auto_export_on_session_end gates, so this silently no-ops when not configured.
try {
    Start-Process -FilePath $memoryd -ArgumentList "sync","export","--auto" `
        -WindowStyle Hidden -ErrorAction SilentlyContinue | Out-Null
} catch {
    # best-effort
}
exit 0
