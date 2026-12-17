"""Configuración central (sobrescribible con variables de entorno)."""
import os

ROOT_DIR = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))


def cargar_env(ruta: str) -> None:
    """Carga KEY=VALUE de un .env sin pisar variables ya definidas (stdlib, sin python-dotenv)."""
    if not os.path.isfile(ruta):
        return
    with open(ruta, encoding="utf-8") as f:
        for linea in f:
            linea = linea.strip()
            if linea and not linea.startswith("#") and "=" in linea:
                k, v = linea.split("=", 1)
                os.environ.setdefault(k.strip(), v.strip().strip('"').strip("'"))


# Los datos reales de la red de casa viven solo en .env (fuera de Git); aquí, valores de ejemplo.
cargar_env(os.path.join(ROOT_DIR, ".env"))

IP_LG = os.environ.get("LG_TV_IP", "192.168.1.50")
IP_XIAOMI = os.environ.get("XIAOMI_TV_IP", "192.168.1.51")
MAC_LG = os.environ.get("LG_TV_MAC", "AA:BB:CC:DD:EE:01")
MAC_XIAOMI = os.environ.get("XIAOMI_TV_MAC", "AA:BB:CC:DD:EE:02")
PUERTO = int(os.environ.get("MANDO_PORT", "8899"))
LG_CONFIG_PATH = os.path.expanduser(os.environ.get("LG_CONFIG", "~/.config/lg_tv/config.json"))
XIAOMI_CONFIG_PATH = os.path.expanduser(os.environ.get("XIAOMI_CONFIG", "~/.config/xiaomi_tv/config.json"))
TIMER_FILE_LG = "/tmp/lg_sleep_timer.pid"
TIMER_FILE_XIAOMI_META = "/tmp/xiaomi_sleep_timer.meta"


class Color:
    """Colores ANSI para la salida de terminal."""
    GREEN = '\033[92m'
    BLUE = '\033[94m'
    YELLOW = '\033[93m'
    RED = '\033[91m'
    CYAN = '\033[96m'
    MAGENTA = '\033[95m'
    BOLD = '\033[1m'
    END = '\033[0m'
