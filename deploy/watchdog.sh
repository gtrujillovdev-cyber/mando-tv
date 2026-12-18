#!/usr/bin/env bash
# Watchdog 24/7 de mando-tv en MBP1 (macOS). Lo lanza cron cada minuto:
#   * * * * * ~/mando-tv/watchdog.sh
# Si el proceso no existe o /api/health no responde en 2,5 s, lo relanza.
# Los datos de la red (IPs, MACs, ACESTREAM_API_HOST) van en ~/mando-tv/.env.
set -uo pipefail

export PATH="/usr/local/bin:/opt/homebrew/bin:/usr/bin:/bin:/usr/sbin:/sbin:$PATH"
APP_DIR="$HOME/mando-tv"
export PYTHONPATH="$APP_DIR"
LOG_DIR="$APP_DIR/logs"
LOG_FILE="$LOG_DIR/mando_tv.log"

mkdir -p "$LOG_DIR"
cd "$APP_DIR" || exit 1

PROCESO='[pP]ython([0-9.]+)?( -u)? -m mando_tv$'
if curl -fs --max-time 2.5 http://127.0.0.1:8899/api/health >/dev/null 2>&1; then
    exit 0
fi

echo "[$(date)] [WATCHDOG] Fallo de salud. Reiniciando..." >> "$LOG_FILE"
pkill -TERM -f "$PROCESO" >/dev/null 2>&1 || true
sleep 1
# launchd puede haberlo relanzado ya.
if pgrep -f "$PROCESO" >/dev/null 2>&1; then
    echo "[$(date)] [WATCHDOG] Proceso presente tras TERM. Se evita duplicarlo." >> "$LOG_FILE"
    exit 0
fi
nohup /usr/bin/python3 -u -m mando_tv >> "$LOG_FILE" 2>&1 &
echo "[$(date)] [WATCHDOG] Arranque solicitado con PID $!" >> "$LOG_FILE"
