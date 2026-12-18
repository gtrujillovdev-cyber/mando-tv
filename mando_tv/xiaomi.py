"""Control de la Xiaomi TV (Android TV vía shell ADB persistente + cola prioritaria)."""
from collections import deque
import os
import re
import select
import socket
import subprocess
import threading
import time
import uuid
from typing import Any, Callable, Deque, Dict, List, Optional, Tuple
from .config import Color, MAC_XIAOMI, TIMER_FILE_XIAOMI_META
from .wol import enviar_wol
from . import discovery, metrics, timers

_wol_ts: float = 0.0
BOOT_SEGUNDOS = 60

_adb_conectado: bool = False
_adb_saneado: bool = False
_adb_lock = threading.Lock()

_vol_min: int = 0
_vol_max: int = 100

_info_cache: Dict[str, Any] = {
    "state": "standby",
    "online": False,
    "volume": 0,
    "volume_raw": 0,
    "volume_max": 100,
    "muted": False,
    "audio_device": "speaker",
    "backlight": 0,
}
_info_cache_ts: float = 0.0
_last_interactive_ts: float = 0.0
INFO_CACHE_TTL = 10.0
# 'dumpsys audio' cuesta ~0,5 s en la TV; solo se lee entero (para Muted) cada AUDIO_FULL_TTL.
AUDIO_FULL_TTL = 60.0
_audio_full_ts: float = 0.0
INFO_NEG_TTL = 3.0

_state_listeners_lock = threading.Lock()
_state_listeners: List[Callable[[Dict[str, Any]], None]] = []


def registrar_listener_estado(cb: Callable[[Dict[str, Any]], None]) -> None:
    """Registra un callback invocado cuando cambia el estado o volumen de Xiaomi."""
    with _state_listeners_lock:
        if cb not in _state_listeners:
            _state_listeners.append(cb)


def _notificar_estado() -> None:
    snap = dict(_info_cache)
    with _state_listeners_lock:
        listeners = list(_state_listeners)
    for cb in listeners:
        try:
            cb(snap)
        except Exception:
            pass


def invalidar_cache_xiaomi() -> None:
    global _info_cache_ts
    _info_cache_ts = 0.0


class _AdbShell:
    """Sesión interactiva persistente `adb -s <ip>:5555 shell` sin fork por pulsación."""

    def __init__(self) -> None:
        self._proc: Optional[subprocess.Popen] = None
        self._ip: str = ""

    def close(self) -> None:
        proc = self._proc
        self._proc = None
        self._ip = ""
        if proc is not None:
            try:
                if proc.stdin:
                    proc.stdin.close()
            except Exception:
                pass
            try:
                proc.terminate()
                proc.wait(timeout=1.0)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass

    def _ensure(self, ip: str) -> subprocess.Popen:
        if self._proc is not None and self._proc.poll() is None and self._ip == ip:
            return self._proc
        self.close()
        proc = subprocess.Popen(
            ["adb", "-s", f"{ip}:5555", "shell"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            bufsize=0,
        )
        self._proc = proc
        self._ip = ip
        return proc

    def exec(self, ip: str, comando_shell: str, timeout: float) -> Tuple[int, str]:
        proc = self._ensure(ip)
        if proc.stdin is None or proc.stdout is None:
            self.close()
            raise RuntimeError("ADB shell sin pipes")
        token = uuid.uuid4().hex[:10]
        marker_re = re.compile(rb"__M_RC_(-?\d+)_" + token.encode("ascii") + rb"__\r?\n")
        cmd_line = "({cmd}); printf '\\n__M_RC_%d_%s__\\n' $? '{tok}'\n".format(
            cmd=comando_shell,
            tok=token,
        )
        try:
            proc.stdin.write(cmd_line.encode("utf-8"))
            proc.stdin.flush()
        except Exception:
            self.close()
            raise

        fd = proc.stdout.fileno()
        buf = bytearray()
        deadline = time.time() + max(0.2, float(timeout))
        while True:
            m = marker_re.search(buf)
            if m:
                rc = int(m.group(1))
                out = bytes(buf[:m.start()]).decode("utf-8", errors="replace").strip()
                return rc, out

            remaining = deadline - time.time()
            if remaining <= 0:
                self.close()
                raise TimeoutError(f"ADB shell timeout ({timeout}s)")

            ready, _, _ = select.select([fd], [], [], min(0.25, remaining))
            if not ready:
                continue
            chunk = os.read(fd, 8192)
            if not chunk:
                self.close()
                raise ConnectionError("ADB shell cerrado")
            buf.extend(chunk)


_adb_shell = _AdbShell()

_RE_KEYEVENT = re.compile(r"input keyevent (\d+)")


class _MonkeyKeys:
    """Teclas vía `monkey --port` en la TV: una JVM residente en vez de una por pulsación.

    Medido en la Xiaomi real (Android 11, 14 días encendida): `input keyevent` 1,3-3,4 s,
    monkey 7-28 ms. `cmd input` no existe en Android 11 y SELinux bloquea `sendevent`.
    monkey termina al cerrarse su socket, por eso la conexión se mantiene abierta.
    """

    PUERTO_TV = 1080
    PUERTO_LOCAL = 11080
    REARRANQUE_S = 10.0

    def __init__(self) -> None:
        self._sock: Optional[socket.socket] = None
        self._f: Any = None
        self._ip = ""
        self._arranque_ts = 0.0

    def close(self) -> None:
        sock, self._sock, self._f, self._ip = self._sock, None, None, ""
        if sock is not None:
            try:
                sock.close()
            except Exception:
                pass

    def press(self, ip: str, keycode: str) -> bool:
        """True si monkey confirmó la tecla; False para que el llamador use `input keyevent`."""
        try:
            if self._f is None or self._ip != ip:
                self.close()
                subprocess.run(
                    ["adb", "-s", f"{ip}:5555", "forward", f"tcp:{self.PUERTO_LOCAL}", f"tcp:{self.PUERTO_TV}"],
                    stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, timeout=2.0, check=True,
                )
                self._sock = socket.create_connection(("127.0.0.1", self.PUERTO_LOCAL), timeout=1.5)
                self._f = self._sock.makefile("rwb", buffering=0)
                self._ip = ip
            self._f.write(f"press {keycode}\n".encode("ascii"))
            if self._f.readline().startswith(b"OK"):
                return True
        except Exception:
            pass
        self.close()
        self._arrancar(ip)
        return False

    def _arrancar(self, ip: str) -> None:
        # Arranca en segundo plano (~4 s); mientras, las teclas van por la vía lenta.
        if time.time() - self._arranque_ts < self.REARRANQUE_S:
            return
        self._arranque_ts = time.time()
        try:
            _adb_shell.exec(
                ip,
                f"pidof com.android.commands.monkey >/dev/null || "
                f"(nohup monkey --port {self.PUERTO_TV} >/dev/null 2>&1 &)",
                2.0,
            )
        except Exception:
            _adb_shell.close()


_monkey = _MonkeyKeys()


def conectar_adb_xiaomi() -> bool:
    global _adb_conectado, _adb_saneado
    ip = discovery.resolver_ip_xiaomi()
    if not discovery.puerto_abierto(ip, 5555, timeout=0.25):
        _adb_conectado = False
        _adb_saneado = False
        _adb_shell.close()
        return False
    try:
        res = subprocess.run(
            ["adb", "connect", f"{ip}:5555"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            timeout=2.0,
        )
        _adb_conectado = (res.returncode == 0)
        if not _adb_conectado:
            _adb_shell.close()
    except Exception:
        _adb_conectado = False
        _adb_saneado = False
        _adb_shell.close()
    return _adb_conectado


def esperar_xiaomi(timeout: float = 8.0) -> bool:
    """Espera brevemente a que el puerto ADB 5555 de la Xiaomi responda tras WoL."""
    fin = time.time() + timeout
    while time.time() < fin:
        ip = discovery.resolver_ip_xiaomi()
        if discovery.puerto_abierto(ip, 5555, timeout=0.3):
            return True
        time.sleep(0.4)
    return False


def _ejecutar_adb_raw(ip: str, comando_shell: str, timeout: float):
    """Ejecuta un comando en el shell ADB persistente devolviendo CompletedProcess."""
    rc, out = _adb_shell.exec(ip, comando_shell, timeout)
    return subprocess.CompletedProcess(
        args=["adb", "-s", f"{ip}:5555", "shell", comando_shell],
        returncode=rc,
        stdout=out,
        stderr="",
    )


def ejecutar_adb_xiaomi(comando_shell: str, timeout: float = 2.5, invalidar_cache: bool = True):
    global _adb_conectado, _adb_saneado, _last_interactive_ts
    t0 = time.perf_counter()
    with _adb_lock:
        if invalidar_cache:
            _last_interactive_ts = time.time()
        ip = discovery.resolver_ip_xiaomi()
        if not _adb_conectado and not conectar_adb_xiaomi():
            metrics.record_op("xiaomi", comando_shell[:32], 0.0, (time.perf_counter() - t0) * 1000.0, False, "disconnected")
            return None
        m = _RE_KEYEVENT.fullmatch(comando_shell)
        if m and _monkey.press(ip, m.group(1)):
            if invalidar_cache:
                invalidar_cache_xiaomi()
            metrics.record_op("xiaomi", comando_shell[:32], 0.0, (time.perf_counter() - t0) * 1000.0, True)
            return subprocess.CompletedProcess(args=["monkey", "press", m.group(1)], returncode=0, stdout="", stderr="")
        try:
            res = _ejecutar_adb_raw(ip, comando_shell, timeout)
            err = ((res.stderr or "") + "\n" + (res.stdout or "")).lower()
            if res.returncode != 0 and ("device not found" in err or "offline" in err or "closed" in err):
                _adb_conectado = False
                _adb_shell.close()
                if conectar_adb_xiaomi():
                    ip = discovery.resolver_ip_xiaomi()
                    res = _ejecutar_adb_raw(ip, comando_shell, timeout)
            if invalidar_cache:
                invalidar_cache_xiaomi()
            metrics.record_op(
                "xiaomi",
                comando_shell[:32],
                0.0,
                (time.perf_counter() - t0) * 1000.0,
                res.returncode == 0,
            )
            return res
        except Exception as exc:
            _adb_conectado = False
            _adb_saneado = False
            _adb_shell.close()
            # Reintento único reconectando ADB si el puerto sigue abierto
            try:
                if conectar_adb_xiaomi():
                    ip = discovery.resolver_ip_xiaomi()
                    res = _ejecutar_adb_raw(ip, comando_shell, timeout)
                    if invalidar_cache:
                        invalidar_cache_xiaomi()
                    metrics.record_op(
                        "xiaomi",
                        comando_shell[:32],
                        0.0,
                        (time.perf_counter() - t0) * 1000.0,
                        res.returncode == 0,
                    )
                    return res
            except Exception:
                pass
            metrics.record_op(
                "xiaomi",
                comando_shell[:32],
                0.0,
                (time.perf_counter() - t0) * 1000.0,
                False,
                str(exc),
            )
            return None


class _XiaomiDispatcher:
    """Cola prioritaria por dispositivo: P0 FIFO acotada + P1 coalescing para sliders."""

    def __init__(self) -> None:
        self._cond = threading.Condition()
        self._p0: Deque[Tuple[str, float, Callable[[], Any]]] = deque()
        self._p1: Dict[str, Tuple[float, Callable[[], Any]]] = {}
        self._started = False

    def _ensure_worker(self) -> None:
        if not self._started:
            self._started = True
            t = threading.Thread(target=self._worker_loop, name="xiaomi-worker", daemon=True)
            t.start()

    def enqueue_key(self, op_name: str, fn: Callable[[], Any]) -> bool:
        with self._cond:
            self._ensure_worker()
            # Evitar acumulación de auto-repetición: máx 4 comandos en cola
            if len(self._p0) >= 4 and any(item[0] == op_name for item in self._p0):
                metrics.record_op("xiaomi_drops", op_name, 0.0, 0.0, False, "coalesced_drop")
                return False
            if len(self._p0) >= 6:
                discarded, _, _ = self._p0.popleft()
                metrics.record_op("xiaomi_drops", discarded, 0.0, 0.0, False, "queue_full")
            self._p0.append((op_name, time.perf_counter(), fn))
            self._cond.notify()
            return True

    def enqueue_slider(self, slot: str, fn: Callable[[], Any]) -> None:
        with self._cond:
            self._ensure_worker()
            self._p1[slot] = (time.perf_counter(), fn)
            self._cond.notify()

    def _worker_loop(self) -> None:
        while True:
            fn = None
            op_name = ""
            enqueued_at = 0.0
            with self._cond:
                while not self._p0 and not self._p1:
                    self._cond.wait()
                if self._p0:
                    op_name, enqueued_at, fn = self._p0.popleft()
                else:
                    slot = next(iter(self._p1))
                    enqueued_at, fn = self._p1.pop(slot)
                    op_name = slot
            queue_ms = (time.perf_counter() - enqueued_at) * 1000.0
            t0 = time.perf_counter()
            ok = True
            err = ""
            try:
                res = fn()
                if res is False:
                    ok = False
            except Exception as exc:
                ok = False
                err = str(exc)
            exec_ms = (time.perf_counter() - t0) * 1000.0
            metrics.record_op("xiaomi", op_name, queue_ms, exec_ms, ok, err)


_dispatcher = _XiaomiDispatcher()


def despachar_tecla(op_name: str, comando_shell: str) -> None:
    """Encola una pulsación en la cola prioritaria FIFO acotada de Xiaomi."""
    global _last_interactive_ts
    _last_interactive_ts = time.time()

    def pulsar() -> bool:
        result = ejecutar_adb_xiaomi(comando_shell, timeout=2.0)
        return result is not None and result.returncode == 0

    _dispatcher.enqueue_key(op_name, pulsar)


def despachar_volumen(pct: int) -> None:
    """Encola un ajuste de volumen en el slot coalesced P1."""
    global _last_interactive_ts
    _last_interactive_ts = time.time()
    _dispatcher.enqueue_slider("set_volumen", lambda: xiaomi_volumen(pct, escala_porcentaje=True))


def despachar_brillo(pct: int) -> None:
    """Encola un ajuste de brillo en el slot coalesced P1."""
    global _last_interactive_ts
    _last_interactive_ts = time.time()
    v_xm = max(5, min(100, int(pct)))
    br_xm = max(12, round(v_xm * 255 / 100.0))

    def _apply() -> None:
        res = ejecutar_adb_xiaomi(
            f"settings put global picture_backlight {v_xm}; "
            f"settings put system screen_brightness {br_xm}"
        )
        if res is not None and res.returncode == 0:
            _info_cache["backlight"] = v_xm
            _notificar_estado()

    _dispatcher.enqueue_slider("set_brillo", _apply)


def sanear_ajustes_xiaomi_si_necesario() -> None:
    """Repara ajustes heredados que dejan el panel negro o desincronizan el mando físico."""
    global _adb_saneado
    if _adb_saneado:
        return
    res = ejecutar_adb_xiaomi(
        'echo "S:$(settings get global stay_on_while_plugged_in 2>/dev/null)"; '
        'echo "P:$(settings get global picture_backlight 2>/dev/null)"; '
        'echo "B:$(settings get system screen_brightness 2>/dev/null)"',
        timeout=2.0,
        invalidar_cache=False,
    )
    if not res or res.returncode != 0:
        return
    fixes = []
    for line in (res.stdout or "").splitlines():
        line = line.strip()
        if line.startswith("S:") and line[2:].strip() not in ("", "0", "null"):
            fixes.append("settings put global stay_on_while_plugged_in 0")
        elif line.startswith("P:") and line[2:].strip() == "0":
            fixes.append("settings put global picture_backlight 50")
        elif line.startswith("B:") and line[2:].strip() == "0":
            fixes.append("settings put system screen_brightness 128")
    if fixes:
        ejecutar_adb_xiaomi("; ".join(fixes), timeout=2.5, invalidar_cache=False)
    _adb_saneado = True


def encender_xiaomi() -> bool:
    """Despierta la Xiaomi TV con KEYCODE_WAKEUP y garantiza brillo/energía limpios."""
    global _wol_ts, _adb_saneado
    _wol_ts = time.time()
    ip = discovery.resolver_ip_xiaomi()
    print(f"{Color.CYAN}[*] Despertando Xiaomi TV ({ip})...{Color.END}")
    enviar_wol(MAC_XIAOMI, ip_destino=ip)

    if not discovery.puerto_abierto(ip, 5555, timeout=0.3):
        esperar_xiaomi(timeout=6.0)

    if not conectar_adb_xiaomi():
        print(f"{Color.YELLOW}[!] Xiaomi TV ({ip}): ADB aún no disponible tras WoL.{Color.END}")
        return False

    cmd = (
        "settings put global stay_on_while_plugged_in 0; "
        "P=$(settings get global picture_backlight 2>/dev/null); "
        "[ \"$P\" = \"0\" ] || [ \"$P\" = \"null\" ] && settings put global picture_backlight 50; "
        "B=$(settings get system screen_brightness 2>/dev/null); "
        "[ \"$B\" = \"0\" ] || [ \"$B\" = \"null\" ] && settings put system screen_brightness 128; "
        "V=$(settings get system volume_music_speaker 2>/dev/null); "
        "[ \"$V\" = \"0\" ] && cmd media_session volume --stream 3 --set 10 >/dev/null 2>&1; "
        "input keyevent 224"
    )
    ejecutar_adb_xiaomi(cmd, timeout=3.0)
    _adb_saneado = True
    print(f"{Color.GREEN}[✓] Xiaomi TV: Pantalla encendida y mando físico sincronizado.{Color.END}")
    return True


def _comando_sleep_seguro() -> str:
    """Comando ADB idempotente para pausar y suspender la Xiaomi sin dejar brillo/backlight a 0."""
    return (
        "cmd media_session dispatch pause >/dev/null 2>&1; "
        "settings put global stay_on_while_plugged_in 0; "
        "P=$(settings get global picture_backlight 2>/dev/null); "
        "[ \"$P\" = \"0\" ] || [ \"$P\" = \"null\" ] && settings put global picture_backlight 50; "
        "B=$(settings get system screen_brightness 2>/dev/null); "
        "[ \"$B\" = \"0\" ] || [ \"$B\" = \"null\" ] && settings put system screen_brightness 128; "
        "input keyevent 223"
    )


def programar_temporizador_xiaomi(minutos: float = 90.0):
    """Programa el temporizador interno persistido para suspender la Xiaomi."""
    timers.programar_timer("xiaomi", minutos, apagar_xiaomi_si_despierta)


def cancelar_temporizador_xiaomi(silencioso: bool = False):
    had = timers.cancelar_timer("xiaomi")
    if not silencioso:
        if had:
            print(f"{Color.GREEN}[✓] Xiaomi TV: Temporizador de apagado cancelado.{Color.END}")
        else:
            print(f"{Color.CYAN}[*] Xiaomi TV: No había temporizadores activos.{Color.END}")


def apagar_xiaomi_si_despierta():
    """Ejecutado al vencer el temporizador: suspende la Xiaomi solo si está despierta."""
    timers.cancelar_timer("xiaomi")
    if os.path.exists(TIMER_FILE_XIAOMI_META):
        try:
            os.remove(TIMER_FILE_XIAOMI_META)
        except Exception:
            pass
    ip = discovery.resolver_ip_xiaomi()
    if not discovery.puerto_abierto(ip, 5555, timeout=0.5):
        return
    cmd = f'dumpsys power | grep -qE "mWakefulness=(Awake|Dreaming)" && ({_comando_sleep_seguro()})'
    ejecutar_adb_xiaomi(cmd, timeout=4.0)


def apagar_xiaomi(forzar_apagado_total: bool = False):
    """Suspende la Xiaomi TV con KEYCODE_SLEEP sin dejar backlight=0 ni mute bloqueados."""
    global _wol_ts
    _wol_ts = 0.0
    print(f"{Color.CYAN}[*] Suspendiendo Xiaomi TV (KEYCODE_SLEEP compatible con mando físico)...{Color.END}")
    cancelar_temporizador_xiaomi(silencioso=True)
    ejecutar_adb_xiaomi(_comando_sleep_seguro(), timeout=3.0)
    print(f"{Color.GREEN}[✓] Xiaomi TV: Suspendida limpiamente (lista para despertar con el mando físico).{Color.END}")


def xiaomi_noche(minutos: float = 90.0):
    print(f"\n{Color.BOLD}🌙 [XIAOMI TV] ACTIVANDO MODO NOCHE...{Color.END}")
    print(f"  • Retroiluminación: {Color.CYAN}6%{Color.END}")
    con_timer = minutos and minutos > 0
    if con_timer:
        print(f"  • Temporizador de apagado: {Color.CYAN}{minutos} minutos ({minutos/60:.1f}h){Color.END}")
    else:
        print(f"  • Temporizador de apagado: {Color.CYAN}Desactivado{Color.END}")

    ejecutar_adb_xiaomi("settings put global picture_backlight 6 && settings put system screen_brightness 15")
    if con_timer:
        programar_temporizador_xiaomi(minutos)
        print(f"{Color.GREEN}[✓] Xiaomi TV: Retroiluminación al 6% y temporizador de {int(minutos)}m activado.{Color.END}\n")
    else:
        cancelar_temporizador_xiaomi(silencioso=True)
        print(f"{Color.GREEN}[✓] Xiaomi TV: Retroiluminación al 6% (sin temporizador).{Color.END}\n")


def xiaomi_dia():
    print(f"\n{Color.BOLD}☀️ [XIAOMI TV] ACTIVANDO MODO DÍA...{Color.END}")
    ejecutar_adb_xiaomi("settings put global picture_backlight 100 && settings put system screen_brightness 255")
    print(f"{Color.GREEN}[✓] Xiaomi TV: Retroiluminación al 100% y brillo máximo activado.{Color.END}\n")


def xiaomi_cine():
    print(f"\n{Color.BOLD}🎬 [XIAOMI TV] ACTIVANDO MODO CINE (MODO PELÍCULA)...{Color.END}")
    ejecutar_adb_xiaomi("settings put global picture_mode 1 && settings put system tv_picture_video_game_mode 0 && settings put global tv_picture_video_allm 0")
    print(f"{Color.GREEN}[✓] Xiaomi TV: Modo Película D65 activo.{Color.END}\n")


def xiaomi_juego():
    print(f"\n{Color.BOLD}🎮 [XIAOMI TV] ACTIVANDO MODO JUEGO (LATENCIA MÍNIMA Y ALLM)...{Color.END}")
    ejecutar_adb_xiaomi("settings put global picture_mode 5 && settings put system tv_picture_video_game_mode 1 && settings put global tv_picture_video_allm 1")
    print(f"{Color.GREEN}[✓] Xiaomi TV: Modo Juego activo (Bypass de procesado y ALLM activado).{Color.END}\n")


def xiaomi_descanso():
    print(f"\n{Color.BOLD}👁️ [XIAOMI TV] ACTIVANDO MODO DESCANSO VISUAL...{Color.END}")
    ejecutar_adb_xiaomi("settings put global picture_backlight 25 && settings put system screen_brightness 40")
    print(f"{Color.GREEN}[✓] Xiaomi TV: Modo Descanso Visual activado (brillo atenuado para no forzar la vista).{Color.END}\n")


def xiaomi_vol_up():
    ejecutar_adb_xiaomi("cmd media_session volume --show --stream 3 --adj raise")


def xiaomi_vol_down():
    ejecutar_adb_xiaomi("cmd media_session volume --show --stream 3 --adj lower")


def xiaomi_play_pause():
    ejecutar_adb_xiaomi("cmd media_session dispatch play-pause")


def xiaomi_rewind():
    ejecutar_adb_xiaomi("cmd media_session dispatch rewind")


def xiaomi_fast_forward():
    ejecutar_adb_xiaomi("cmd media_session dispatch fast-forward")


def xiaomi_volumen(nivel: int, escala_porcentaje: bool = False):
    global _vol_min, _vol_max
    max_v = _vol_max if _vol_max > 0 else 100
    min_v = _vol_min
    if escala_porcentaje:
        pct = max(0, min(100, int(nivel)))
        nivel_android = max(min_v, min(max_v, round((pct * max_v) / 100.0)))
    else:
        nivel_android = max(min_v, min(max_v, int(nivel)))
    res = ejecutar_adb_xiaomi(f"cmd media_session volume --show --stream 3 --set {nivel_android}")
    vol_pct = max(0, min(100, round((nivel_android * 100.0) / max_v))) if max_v > 0 else nivel_android
    if res is not None and res.returncode == 0:
        _info_cache["volume"] = vol_pct
        _info_cache["volume_raw"] = nivel_android
        _info_cache["volume_max"] = max_v
        _notificar_estado()
    print(f"{Color.GREEN}[✓] Xiaomi TV: Volumen ajustado a {nivel_android}/{max_v} ({vol_pct}%).{Color.END}")


def xiaomi_mute():
    global _audio_full_ts
    _audio_full_ts = 0.0  # fuerza leer 'Muted' de dumpsys audio en la próxima consulta
    ejecutar_adb_xiaomi("input keyevent 164")
    print(f"{Color.GREEN}[✓] Xiaomi TV: Mute conmutado.{Color.END}")


def _parsear_estado_xiaomi(stdout: str) -> Dict[str, Any]:
    """Parsea salida combinada de dumpsys power + dumpsys audio STREAM_MUSIC + settings."""
    global _vol_min, _vol_max
    wake_state = ""
    display_state = ""
    vol = 0
    vol_raw = 0
    vol_max = _vol_max
    vol_min = _vol_min
    muted = bool(_info_cache.get("muted", False))
    audio_device = _info_cache.get("audio_device", "speaker")
    backlight = 0
    raw_pic_backlight: Optional[int] = None
    leyo_brillo = False
    leyo_audio_dumpsys = False
    legacy_vol_raw: Optional[int] = None

    for line in (stdout or "").splitlines():
        s = line.strip()
        if not s:
            continue
        low = s.lower()
        if "mwakefulness=" in low:
            if "awake" in low:
                wake_state = "awake"
            elif "dreaming" in low:
                wake_state = "dreaming"
            elif "asleep" in low or "dozing" in low:
                wake_state = "asleep"
        elif "display power:" in low or "state=" in low:
            if "state=on" in low:
                display_state = "on"
            elif "state=off" in low:
                display_state = "off"
        elif s.startswith("Muted:") and "Internally" not in s:
            muted = "true" in low
            leyo_audio_dumpsys = True
        elif s.startswith("Min:"):
            m = re.search(r"Min:\s*(\d+)", s)
            if m:
                vol_min = int(m.group(1))
                _vol_min = vol_min
        elif s.startswith("Max:"):
            m = re.search(r"Max:\s*(\d+)", s)
            if m:
                parsed_max = int(m.group(1))
                if parsed_max > 0:
                    vol_max = parsed_max
                    _vol_max = parsed_max
                    leyo_audio_dumpsys = True
        elif s.startswith("streamVolume:"):
            m = re.search(r"streamVolume:\s*(\d+)", s)
            if m:
                vol_raw = int(m.group(1))
                leyo_audio_dumpsys = True
        elif "volume is " in s:
            # Salida real de 'cmd media_session volume --stream 3 --get': "[v] volume is 7 in range [0..15]"
            m = re.search(r"volume is (\d+) in range \[(\d+)\.\.(\d+)\]", s)
            if m and int(m.group(3)) > 0:
                vol_raw, vol_min, vol_max = int(m.group(1)), int(m.group(2)), int(m.group(3))
                _vol_min, _vol_max = vol_min, vol_max
                leyo_audio_dumpsys = True
        elif s.startswith("Devices:"):
            audio_device = s.split(":", 1)[1].strip() or audio_device
        elif s.startswith("P:"):
            raw = s[2:].strip()
            if raw.isdigit():
                raw_pic_backlight = max(0, min(100, int(raw)))
                leyo_brillo = True
        elif s.startswith("B:"):
            raw = s[2:].strip()
            if raw.isdigit():
                backlight = min(100, max(0, round((int(raw) / 255.0) * 100.0)))
                leyo_brillo = True
        elif s.startswith("V:"):
            raw = s[2:].strip()
            if raw.isdigit():
                legacy_vol_raw = int(raw)

    if raw_pic_backlight is not None:
        backlight = raw_pic_backlight

    if leyo_audio_dumpsys and vol_max > 0:
        vol = max(0, min(100, round((vol_raw * 100.0) / vol_max)))
    elif legacy_vol_raw is not None:
        vol_raw = legacy_vol_raw
        denom = float(vol_max) if vol_max > 0 else 100.0
        vol = max(0, min(100, round((legacy_vol_raw / denom) * 100.0)))
    else:
        # Sin lectura de audio (comando fallido o formato inesperado): conservar el último volumen, no poner 0
        vol = int(_info_cache.get("volume", 0))
        vol_raw = int(_info_cache.get("volume_raw", 0))

    if wake_state == "asleep" or display_state == "off":
        awake = False
    elif wake_state == "dreaming":
        awake = (display_state != "off")
    else:
        awake = True

    is_on = awake and (backlight > 0 if leyo_brillo else True)
    return {
        "is_on": is_on,
        "volume": vol if is_on else 0,
        "volume_raw": vol_raw if is_on else 0,
        "volume_max": vol_max,
        "muted": muted if is_on else False,
        "audio_device": audio_device,
        "backlight": backlight if is_on else 0,
    }


def estado_y_info_xiaomi() -> Dict[str, Any]:
    """Devuelve estado real (on/booting/standby), volumen dinámico y retroiluminación."""
    global _info_cache, _info_cache_ts, _audio_full_ts
    ahora = time.time()
    if ahora - _info_cache_ts < INFO_CACHE_TTL and _info_cache_ts > 0:
        return dict(_info_cache)
    if (ahora - _last_interactive_ts < 1.2) and _info_cache.get("state") == "on":
        return dict(_info_cache)

    ip = discovery.resolver_ip_xiaomi()
    if not discovery.puerto_abierto(ip, 5555, timeout=0.2):
        st = "booting" if (ahora - _wol_ts < BOOT_SEGUNDOS) else "standby"
        _info_cache = {
            "state": st,
            "online": False,
            "volume": 0,
            "volume_raw": 0,
            "volume_max": _vol_max,
            "muted": False,
            "audio_device": _info_cache.get("audio_device", "speaker"),
            "backlight": 0,
        }
        _info_cache_ts = ahora - (INFO_CACHE_TTL - INFO_NEG_TTL)
        return dict(_info_cache)

    sanear_ajustes_xiaomi_si_necesario()

    audio_full = (ahora - _audio_full_ts) >= AUDIO_FULL_TTL
    cmd_audio = (
        'dumpsys audio | awk \'/- STREAM_MUSIC:/{f=1;print;next} f && /^- STREAM_/{exit} f{print}\'; '
        if audio_full else 'cmd media_session volume --stream 3 --get 2>/dev/null; '
    )
    cmd_estado = (
        'dumpsys power | grep -E "mWakefulness=|Display Power: state=" | head -n 4; '
        'echo "---AUDIO---"; '
        + cmd_audio +
        'echo "---PIC---"; '
        'echo "P:$(settings get global picture_backlight 2>/dev/null)"; '
        'echo "B:$(settings get system screen_brightness 2>/dev/null)"'
    )
    res = None
    adb_ok = False
    try:
        res = ejecutar_adb_xiaomi(cmd_estado, timeout=2.0, invalidar_cache=False)
        if not res or res.returncode != 0 or not (res.stdout or "").strip():
            if conectar_adb_xiaomi():
                res = ejecutar_adb_xiaomi(cmd_estado, timeout=2.0, invalidar_cache=False)
        if res and res.stdout and res.stdout.strip():
            adb_ok = True
    except Exception:
        pass

    if not adb_ok:
        if _info_cache.get("state") == "on":
            _info_cache_ts = time.time() - INFO_CACHE_TTL + 1.0
            return dict(_info_cache)
        st = "booting" if (ahora - _wol_ts < BOOT_SEGUNDOS) else "standby"
        _info_cache = {
            "state": st,
            "online": False,
            "volume": 0,
            "volume_raw": 0,
            "volume_max": _vol_max,
            "muted": False,
            "audio_device": _info_cache.get("audio_device", "speaker"),
            "backlight": 0,
        }
        _info_cache_ts = time.time() - INFO_CACHE_TTL + 1.0
        return dict(_info_cache)

    parsed = _parsear_estado_xiaomi(res.stdout)
    if audio_full:
        _audio_full_ts = ahora
    is_on = parsed["is_on"]
    state = "on" if is_on else ("booting" if (ahora - _wol_ts < BOOT_SEGUNDOS) else "standby")
    _info_cache = {
        "state": state,
        "online": is_on,
        "volume": parsed["volume"],
        "volume_raw": parsed["volume_raw"],
        "volume_max": parsed["volume_max"],
        "muted": parsed["muted"],
        "audio_device": parsed["audio_device"],
        "backlight": parsed["backlight"],
    }
    _info_cache_ts = time.time()
    return dict(_info_cache)


def obtener_info_xiaomi() -> dict:
    """Lee retroiluminación y volumen actuales de la Xiaomi vía ADB (compatibilidad)."""
    info = estado_y_info_xiaomi()
    return {
        "volume": info["volume"],
        "backlight": info["backlight"],
        "volume_max": info.get("volume_max", _vol_max),
        "muted": info.get("muted", False),
    }
