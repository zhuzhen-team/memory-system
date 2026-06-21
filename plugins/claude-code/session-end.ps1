# Claude Code SessionEnd hook (Windows PowerShell)
#
# Reads the SessionEnd JSON payload from stdin and pipes it to
# `memoryd capture`. Mirrors session-end.sh / session-end.py.
#
# NOTE: `memoryd capture` reads the payload on stdin and only accepts
# --source; it has no --client / --transcript flags.
$payload = [Console]::In.ReadToEnd()

$memoryd = (Get-Command memoryd -ErrorAction SilentlyContinue).Source
if (-not $memoryd) { $memoryd = "memoryd" }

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
