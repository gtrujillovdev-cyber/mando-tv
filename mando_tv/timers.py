"""Temporizadores de apagado con scheduler interno y persistencia JSON atómica."""
import json
import os
import threading
import time
from typing import Callable, Dict, Optional
from .config import TIMER_FILE_LG, TIMER_FILE_XIAOMI_META
from . import metrics

TIMER_JSON_FILES: Dict[str, str] = {
    "lg": "/tmp/mando_tv_timer_lg.json",
    "xiaomi": "/tmp/mando_tv_timer_xiaomi.json",
}

_LEGACY_FILES: Dict[str, str] = {
    "lg": TIMER_FILE_LG,
    "xiaomi": TIMER_FILE_XIAOMI_META,
}

_lock = threading.Lock()
_active_timers: Dict[str, threading.Timer] = {}
_active_meta: Dict[str, Dict[str, float]] = {}
_state_listeners: list = []


def registrar_listener_timer(cb: Callable[[], None]) -> None:
    """Registra un callback a invocar cuando cambia un temporizador."""
    with _lock:
        if cb not in _state_listeners:
            _state_listeners.append(cb)


def _notificar_cambio() -> None:
    with _lock:
        listeners = list(_state_listeners)
    for cb in listeners:
        try:
            cb()
        except Exception:
            pass


def _json_path(dispositivo: str) -> str:
    return TIMER_JSON_FILES.get(dispositivo, "/tmp/mando_tv_timer_{}.json".format(dispositivo))


def _escribir_json_atomico(ruta: str, data: Dict[str, float]) -> None:
    parent = os.path.dirname(ruta)
    if parent:
        os.makedirs(parent, exist_ok=True)
    tmp = "{}.{}.tmp".format(ruta, threading.get_ident())
    with open(tmp, "w", encoding="utf-8") as f:
        json.dump(data, f)
    os.replace(tmp, ruta)


def _eliminar_archivo(ruta: Optional[str]) -> bool:
    if not ruta:
        return False
    try:
        if os.path.exists(ruta):
            os.remove(ruta)
            return True
    except OSError:
        pass
    return False


def _leer_legacy_restante(ruta: str) -> int:
    if not ruta or not os.path.exists(ruta):
        return 0
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            parts = f.read().strip().split(":")
        if len(parts) >= 2:
            dur, ini = parts[-2], parts[-1]
            restante = int(dur) - (int(time.time()) - int(ini))
            if restante <= 0:
                _eliminar_archivo(ruta)
                return 0
            return restante
    except Exception:
        pass
    return 0


def _leer_json_meta(dispositivo: str) -> Optional[Dict[str, float]]:
    ruta = _json_path(dispositivo)
    if not os.path.exists(ruta):
        return None
    try:
        with open(ruta, "r", encoding="utf-8") as f:
            data = json.load(f)
        expires_at = float(data.get("expires_at", 0.0))
        duration = int(data.get("duration", 0))
        if expires_at <= time.time():
            _eliminar_archivo(ruta)
            return None
        return {"expires_at": expires_at, "duration": float(duration)}
    except Exception:
        _eliminar_archivo(ruta)
        return None


def _lanzar_timer_interno(
    dispositivo: str,
    delay_s: float,
    expires_at: float,
    duration: int,
    callback: Callable[[], None],
) -> None:
    def _on_fire() -> None:
        with _lock:
            current_meta = _active_meta.get(dispositivo)
            # Evitar borrar un timer nuevo que reemplazó a este justo al dispararse
            if current_meta and abs(current_meta["expires_at"] - expires_at) < 0.01:
                _active_timers.pop(dispositivo, None)
                _active_meta.pop(dispositivo, None)
                _eliminar_archivo(_json_path(dispositivo))
                _eliminar_archivo(_LEGACY_FILES.get(dispositivo))
        _notificar_cambio()
        metrics.log_event("INFO", "timers", "Temporizador vencido, ejecutando apagado", device=dispositivo)
        try:
            callback()
        except Exception as exc:
            metrics.log_event("ERROR", "timers", "Error ejecutando callback de timer", device=dispositivo, error=str(exc))

    timer = threading.Timer(max(0.1, delay_s), _on_fire)
    timer.daemon = True
    timer.name = "timer-{}".format(dispositivo)
    with _lock:
        prev = _active_timers.pop(dispositivo, None)
        if prev is not None:
            prev.cancel()
        _active_timers[dispositivo] = timer
        _active_meta[dispositivo] = {"expires_at": expires_at, "duration": float(duration)}
    timer.start()


def programar_timer(dispositivo: str, minutos: float, callback: Callable[[], None]) -> int:
    """Programa un temporizador interno persistido en JSON sin procesos sleep/nohup."""
    segundos = max(1, int(round(float(minutos) * 60.0)))
    expires_at = time.time() + segundos
    _eliminar_archivo(_LEGACY_FILES.get(dispositivo))
    try:
        _escribir_json_atomico(
            _json_path(dispositivo),
            {"expires_at": expires_at, "duration": segundos},
        )
    except Exception as exc:
        metrics.log_event("WARN", "timers", "No se pudo persistir timer JSON", device=dispositivo, error=str(exc))

    _lanzar_timer_interno(dispositivo, float(segundos), expires_at, segundos, callback)
    _notificar_cambio()
    return segundos


def cancelar_timer(dispositivo: str) -> bool:
    """Cancela el temporizador activo en memoria y borra su estado persistido."""
    had_timer = False
    with _lock:
        prev = _active_timers.pop(dispositivo, None)
        if prev is not None:
            prev.cancel()
            had_timer = True
        if _active_meta.pop(dispositivo, None) is not None:
            had_timer = True

    if _eliminar_archivo(_json_path(dispositivo)):
        had_timer = True
    if _eliminar_archivo(_LEGACY_FILES.get(dispositivo)):
        had_timer = True

    if had_timer:
        _notificar_cambio()
    return had_timer


def restaurar_timers(callbacks: Dict[str, Callable[[], None]]) -> None:
    """Rehidrata temporizadores aún vigentes tras un reinicio del servidor."""
    for dispositivo, callback in callbacks.items():
        meta = _leer_json_meta(dispositivo)
        if not meta:
            continue
        restante = meta["expires_at"] - time.time()
        if restante <= 0:
            _eliminar_archivo(_json_path(dispositivo))
            continue
        _lanzar_timer_interno(
            dispositivo,
            restante,
            meta["expires_at"],
            int(meta["duration"]),
            callback,
        )
        metrics.log_event(
            "INFO",
            "timers",
            "Temporizador restaurado tras reinicio",
            device=dispositivo,
            remaining_s=int(restante),
        )


def obtener_tiempo_restante_timer(dispositivo: str) -> int:
    """Devuelve los segundos restantes del temporizador o 0 si no hay."""
    ahora = time.time()
    with _lock:
        meta = _active_meta.get(dispositivo)
    if meta is not None:
        restante = int(round(meta["expires_at"] - ahora))
        if restante <= 0:
            cancelar_timer(dispositivo)
            return 0
        return restante

    disk_meta = _leer_json_meta(dispositivo)
    if disk_meta is not None:
        return max(0, int(round(disk_meta["expires_at"] - ahora)))

    legacy_path = _LEGACY_FILES.get(dispositivo)
    if legacy_path:
        return _leer_legacy_restante(legacy_path)
    return 0
