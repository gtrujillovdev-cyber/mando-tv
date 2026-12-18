"""Observabilidad ligera: métricas p50/p95 en memoria y logs estructurados."""
from collections import deque
import math
import threading
import time
from typing import Any, Deque, Dict, List, Tuple

_START_TIME = time.time()
_LOCK = threading.Lock()
_MAX_SAMPLES = 200

# Cada muestra: (ts, op, queue_ms, exec_ms, ok, err)
_SAMPLES: Dict[str, Deque[Tuple[float, str, float, float, bool, str]]] = {
    "lg": deque(maxlen=_MAX_SAMPLES),
    "xiaomi": deque(maxlen=_MAX_SAMPLES),
    "xiaomi_drops": deque(maxlen=_MAX_SAMPLES),
    "http": deque(maxlen=_MAX_SAMPLES),
}


def log_event(level: str, component: str, msg: str, **fields: Any) -> None:
    """Imprime un evento estructurado con timestamp a stdout."""
    ts = time.strftime("%Y-%m-%d %H:%M:%S")
    extras = " ".join(
        "{}={}".format(k, repr(v) if isinstance(v, str) and " " in v else v)
        for k, v in fields.items()
        if v is not None and v != ""
    )
    if extras:
        print("[{}] [{}] [{}] {} | {}".format(ts, level.upper(), component, msg, extras), flush=True)
    else:
        print("[{}] [{}] [{}] {}".format(ts, level.upper(), component, msg), flush=True)


def record_op(
    device: str,
    op: str,
    queue_ms: float,
    exec_ms: float,
    ok: bool,
    error: str = "",
) -> None:
    """Registra una operación en el ring-buffer de métricas."""
    dev = device if device in _SAMPLES else "http"
    sample = (
        time.time(),
        str(op),
        round(max(0.0, float(queue_ms)), 2),
        round(max(0.0, float(exec_ms)), 2),
        bool(ok),
        str(error or "")[:200],
    )
    with _LOCK:
        _SAMPLES[dev].append(sample)


def _percentile(values: List[float], pct: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = min(len(ordered) - 1, max(0, int(math.ceil((pct / 100.0) * len(ordered))) - 1))
    return round(ordered[idx], 2)


def get_health_snapshot() -> Dict[str, Any]:
    """Devuelve métricas agregadas p50/p95, conteos y últimos errores por dispositivo."""
    devices: Dict[str, Any] = {}
    with _LOCK:
        snapshot_copy = {k: list(v) for k, v in _SAMPLES.items()}

    for dev, items in snapshot_copy.items():
        ok_count = sum(1 for s in items if s[4])
        err_count = len(items) - ok_count
        exec_vals = [s[3] for s in items]
        queue_vals = [s[2] for s in items]
        recent_errors = [
            {
                "ts": round(s[0], 3),
                "op": s[1],
                "exec_ms": s[3],
                "error": s[5] or "failed",
            }
            for s in reversed(items)
            if not s[4]
        ][:5]
        devices[dev] = {
            "total": len(items),
            "ok": ok_count,
            "err": err_count,
            "p50_ms": _percentile(exec_vals, 50.0),
            "p95_ms": _percentile(exec_vals, 95.0),
            "queue_p50_ms": _percentile(queue_vals, 50.0),
            "queue_p95_ms": _percentile(queue_vals, 95.0),
            "recent_errors": recent_errors,
        }

    return {
        "ok": True,
        "uptime_s": round(time.time() - _START_TIME, 1),
        "devices": devices,
    }


def reset_metrics() -> None:
    """Limpia el ring-buffer (útil para pruebas)."""
    with _LOCK:
        for dq in _SAMPLES.values():
            dq.clear()
