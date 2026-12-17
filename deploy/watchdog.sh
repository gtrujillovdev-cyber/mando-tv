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

PULSO_OK=false
if pgrep -f "[m]ando_tv" >/dev/null 2>&1; then
    if curl -s --max-time 2.5 http://127.0.0.1:8899/api/health >/dev/null 2>&1; then
        PULSO_OK=true
    fi
fi

if [ "$PULSO_OK" = false ]; then
    echo "[$(date "+%Y-%m-%d %H:%M:%S")] [WATCHDOG] mando_tv no responde o no detectado. Reiniciando..." >> "$LOG_FILE"
    pkill -9 -f "[m]ando_tv" >/dev/null 2>&1 || true
    sleep 1
    nohup /usr/bin/python3 -u -m mando_tv >> "$LOG_FILE" 2>&1 &
    echo "[$(date "+%Y-%m-%d %H:%M:%S")] [WATCHDOG] Proceso relanzado con PID $!" >> "$LOG_FILE"
fi
