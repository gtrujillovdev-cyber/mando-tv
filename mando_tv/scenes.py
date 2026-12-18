"""Escenas conjuntas y control del Mac anfitrión."""
import subprocess
from concurrent.futures import ThreadPoolExecutor
from .config import Color
from .lg import apagar_lg, cancelar_temporizador_lg, encender_lg, lg_cine, lg_descanso, lg_dia, lg_juego, lg_noche
from .xiaomi import apagar_xiaomi, cancelar_temporizador_xiaomi, encender_xiaomi, xiaomi_cine, xiaomi_descanso, xiaomi_dia, xiaomi_juego, xiaomi_noche


def encender_ambas():
    encender_lg()
    encender_xiaomi()


def _paralelo(fn_a, fn_b):
    """Lanza las dos acciones a la vez (una por tele) y devuelve sus resultados."""
    with ThreadPoolExecutor(max_workers=2) as ex:
        fa, fb = ex.submit(fn_a), ex.submit(fn_b)
        return fa.result(), fb.result()


def ir_salon() -> str:
    """Un botón: apaga la Xiaomi (cuarto) y enciende la LG (salón) en paralelo."""
    _, lg_ok = _paralelo(apagar_xiaomi, encender_lg)
    if lg_ok is False:
        return "ERROR: LG sin respuesta. Apagado Xiaomi solicitado"
    return "🛋️ Salón: Encendido LG y apagado Xiaomi solicitados"


def ir_cuarto() -> str:
    """Un botón: apaga la LG y prueba a despertar la Xiaomi (espera ~6 s en encender_xiaomi)."""
    _, xm_ok = _paralelo(apagar_lg, encender_xiaomi)
    if xm_ok is False:
        # shortcut: sin WoL operativo en la Xiaomi (Wi-Fi apagado en standby); quitar el aviso cuando funcione
        return "ERROR: Xiaomi no responde. Usa el mando físico"
    return "🛏️ Cuarto: Encendido Xiaomi y apagado LG solicitados"


def modo_noche(minutos: float = 90.0):
    print(f"\n{Color.BOLD}╔══════════════════════════════════════════════════════════════════╗{Color.END}")
    print(f"{Color.BOLD}║ 🌙 ACTIVANDO MODO NOCHE EN AMBAS TELEVISIONES                    ║{Color.END}")
    print(f"{Color.BOLD}║    Retroiluminación: 6% | Temporizador de apagado: {minutos} min      ║{Color.END}")
    print(f"{Color.BOLD}╚══════════════════════════════════════════════════════════════════╝{Color.END}")
    lg_noche(minutos)
    xiaomi_noche(minutos)


def modo_dia():
    print(f"\n{Color.BOLD}☀️ ACTIVANDO MODO DÍA (100% BRILLO) EN AMBAS TELEVISIONES...{Color.END}")
    lg_dia()
    xiaomi_dia()


def modo_cine():
    print(f"\n{Color.BOLD}🎬 ACTIVANDO MODO CINE (FILMMAKER / D65) EN AMBAS TELEVISIONES...{Color.END}")
    lg_cine()
    xiaomi_cine()


def modo_juego():
    print(f"\n{Color.BOLD}🎮 ACTIVANDO MODO JUEGO (LATENCIA MÍNIMA) EN AMBAS TELEVISIONES...{Color.END}")
    lg_juego()
    xiaomi_juego()


def modo_descanso():
    print(f"\n{Color.BOLD}👁️ ACTIVANDO MODO DESCANSO VISUAL EN AMBAS TELEVISIONES...{Color.END}")
    lg_descanso()
    xiaomi_descanso()


def apagar_ambas_tvs():
    print(f"\n{Color.BOLD}🔌 APAGANDO AMBAS TELEVISIONES...{Color.END}")
    apagar_lg()
    apagar_xiaomi()
    print(f"{Color.GREEN}[✓] Ambas televisiones apagadas con éxito.{Color.END}\n")


def cancelar_todos_temporizadores():
    print(f"\n{Color.CYAN}[*] Cancelando temporizadores de sueño en ambas televisiones...{Color.END}")
    cancelar_temporizador_lg()
    cancelar_temporizador_xiaomi()
    print(f"{Color.GREEN}[✓] Todos los temporizadores cancelados.{Color.END}\n")


# ==============================================================================
# 4. CONTROL DEL MAC M4 (Apagado / Suspensión)
# ==============================================================================
def apagar_m4():
    import platform
    if platform.system() != "Darwin":
        print(f"{Color.YELLOW}[!] apagar_m4() solo funciona en macOS (sistema actual: {platform.system()}).{Color.END}")
        return
    print(f"{Color.RED}[!] Apagando Mac M4...{Color.END}")
    subprocess.run("osascript -e 'tell app \"System Events\" to shut down'", shell=True)


def dormir_m4():
    import platform
    if platform.system() != "Darwin":
        print(f"{Color.YELLOW}[!] dormir_m4() solo funciona en macOS (sistema actual: {platform.system()}).{Color.END}")
        return
    print(f"{Color.CYAN}[*] Poniendo Mac M4 en reposo inmediato...{Color.END}")
    subprocess.run("pmset sleepnow", shell=True)
