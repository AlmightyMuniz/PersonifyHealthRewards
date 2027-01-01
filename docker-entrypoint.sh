#!/usr/bin/env bash
set -euo pipefail

DATA_DIR="${DATA_DIR:-/data}"
CONFIG_PATH="${CONFIG_PATH:-${DATA_DIR}/config.yaml}"
SESSION_MARKER="${DATA_DIR}/.session_v2"

mkdir -p "${DATA_DIR}/browser_profile" "${DATA_DIR}/screenshots"

if [ ! -f "${CONFIG_PATH}" ]; then
    echo "[entrypoint] No config.yaml found at ${CONFIG_PATH} -> copying default config.example.yaml..."
    cp /app/config.example.yaml "${CONFIG_PATH}"
fi

run_novnc_login() {
    echo "[entrypoint] Starting on-demand noVNC session on port 6080..."
    export DISPLAY=:99
    rm -f /tmp/.X99-lock

    Xvfb :99 -screen 0 1280x900x24 -ac &
    local XVFB_PID=$!
    sleep 1

    openbox &
    local OPENBOX_PID=$!

    x11vnc -display :99 -forever -shared -nopw -rfbport 5900 -quiet &
    local VNC_PID=$!

    websockify --web=/usr/share/novnc 6080 localhost:5900 >/dev/null 2>&1 &
    local WS_PID=$!

    echo "=================================================================="
    echo " Open noVNC in your browser: http://<your-server-ip>:${NOVNC_PORT:-6080}/vnc.html"
    echo " Sign in to app.personifyhealth.com; the session will save automatically."
    echo "=================================================================="

    local RC=0
    python -m src.cli --login || RC=$?

    kill "${WS_PID}" "${VNC_PID}" "${OPENBOX_PID}" "${XVFB_PID}" 2>/dev/null || true
    wait "${WS_PID}" "${VNC_PID}" "${OPENBOX_PID}" "${XVFB_PID}" 2>/dev/null || true

    if [ "${RC}" -eq 0 ]; then
        touch "${SESSION_MARKER}"
        echo "[entrypoint] Login session saved!"
    fi
    return "${RC}"
}

# Explicit one-off --login invocation
if [ "${1:-}" = "--login" ]; then
    run_novnc_login
    exit $?
fi

# One-off CLI invocation (e.g. --discover, --force, --dry-run)
if [ "$#" -gt 0 ]; then
    exec python -m src.cli "$@"
fi

# Auto-launch noVNC login on first boot (or when LOGIN_MODE=true), then continue into cron
if [ "${LOGIN_MODE:-false}" = "true" ] || [ ! -f "${SESSION_MARKER}" ]; then
    echo "[entrypoint] First-time setup or LOGIN_MODE=true -> launching noVNC login..."
    run_novnc_login || echo "[entrypoint] Login did not complete; continuing to scheduler (set LOGIN_MODE=true or run --login later)."
fi

# Optional immediate run on container startup
if [ "${RUN_ON_START:-false}" = "true" ]; then
    echo "[entrypoint] RUN_ON_START=true -> running now..."
    xvfb-run -a --server-args="-screen 0 1280x900x24" /usr/local/bin/python -m src.cli --headed || true
fi

CRON_SCHEDULE="${CRON_SCHEDULE:-0 9 * * *}"
CRON_ARGS=""

if [ -n "${SCHEDULE_WINDOW_START:-}" ]; then
    JITTER_MIN="${SCHEDULE_JITTER_MINUTES:-15}"
    CRON_SCHEDULE=$(python -c "
import os
start = os.environ['SCHEDULE_WINDOW_START'].strip()
jitter = max(0, int(os.environ.get('SCHEDULE_JITTER_MINUTES', '15') or 15))
h, m = [int(x) for x in start.split(':')]
total = (h * 60 + m - jitter) % (24 * 60)
print(f'{total % 60} {total // 60} * * *')
")
    CRON_ARGS="--window-jitter"
    echo "[entrypoint] Randomized start: ~${SCHEDULE_WINDOW_START} (±${JITTER_MIN}m)"
fi

LOG_FILE="${DATA_DIR}/background_log.txt"
touch "${LOG_FILE}"

# Keep background log bounded on container restart
if [ "$(wc -l < "${LOG_FILE}")" -gt 2000 ]; then
    tail -n 2000 "${LOG_FILE}" > "${LOG_FILE}.tmp" && mv "${LOG_FILE}.tmp" "${LOG_FILE}"
fi

# Write secrets to a root-only env file sourced by cron (instead of world-readable /etc/environment)
python -c '
import os, shlex
keys = [
    "TZ", "HOME", "PATH", "PYTHONUNBUFFERED", "PLAYWRIGHT_BROWSERS_PATH",
    "DATA_DIR", "CONFIG_PATH", "DISCORD_WEBHOOK_URL",
    "SCHEDULE_WINDOW_START", "SCHEDULE_JITTER_MINUTES",
    "PERSONIFY_EMAIL", "PERSONIFY_PASSWORD",
    "NOVNC_PORT", "NOVNC_PUBLIC_URL",
    "MANUAL_ASSIST_ENABLED", "MANUAL_ASSIST_TIMEOUT_MINUTES",
]
lines = [f"export {k}={shlex.quote(os.environ[k])}" for k in keys if k in os.environ]
with open("/root/.personify.env", "w", encoding="utf-8") as fh:
    fh.write("\n".join(lines) + "\n")
'
chmod 600 /root/.personify.env

cat <<EOF > /etc/cron.d/personify
SHELL=/bin/bash
${CRON_SCHEDULE} root . /root/.personify.env && cd /app && xvfb-run -a --server-args="-screen 0 1280x900x24" /usr/local/bin/python -m src.cli --headed ${CRON_ARGS} >> ${LOG_FILE} 2>&1
EOF
chmod 0644 /etc/cron.d/personify

echo "[entrypoint] Cron scheduled: '${CRON_SCHEDULE}' (TZ=${TZ:-UTC})"
echo "[entrypoint] Tailing ${LOG_FILE}..."

cron
exec tail -F "${LOG_FILE}"
