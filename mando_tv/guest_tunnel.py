"""Gestor de túnel temporal HTTPS (Cloudflare Quick Tunnel) para acceso de invitados sin Wi-Fi."""
import atexit
import hmac
import os
import re
import secrets
import shutil
import subprocess
import threading
import time
from typing import Any, Dict, Optional

DEFAULT_TTL_S = int(os.environ.get("MANDO_GUEST_TTL_S", "21600"))
_TRYCF_RE = re.compile(r"https://[a-z0-9-]+\.trycloudflare\.com")

_lock = threading.Lock()
_proc: Optional[subprocess.Popen] = None
_base_url: str = ""
_token: str = ""
_expires_at: float = 0.0
_timer: Optional[threading.Timer] = None


def _find_cloudflared() -> Optional[str]:
    found = shutil.which("cloudflared")
    if found:
        return found
    for candidate in ("/opt/homebrew/bin/cloudflared", "/usr/local/bin/cloudflared"):
        if os.path.isfile(candidate) and os.access(candidate, os.X_OK):
            return candidate
    return None


def is_cloudflared_available() -> bool:
    return bool(os.environ.get("MANDO_PUBLIC_URL") or _find_cloudflared())


def _cancel_timer_locked() -> None:
    global _timer
    if _timer is not None:
        try:
            _timer.cancel()
        except Exception:
            pass
        _timer = None


def _terminate_proc(proc: Optional[subprocess.Popen]) -> None:
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.terminate()
            try:
                proc.wait(timeout=2.0)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.wait(timeout=1.0)
    except Exception:
        pass
    try:
        if proc.stdout:
            proc.stdout.close()
    except Exception:
        pass


def _clear_state_locked() -> Optional[subprocess.Popen]:
    global _proc, _base_url, _token, _expires_at
    _cancel_timer_locked()
    old_proc = _proc
    _proc = None
    _base_url = ""
    _token = ""
    _expires_at = 0.0
    return old_proc


def _is_active_locked(now: Optional[float] = None) -> bool:
    if not _base_url or not _token:
        return False
    t = time.time() if now is None else now
    if _expires_at <= t:
        return False
    if _proc is not None and _proc.poll() is not None:
        return False
    return True


def _schedule_expiry_locked(ttl_s: int) -> None:
    global _timer
    _cancel_timer_locked()
    t = threading.Timer(max(1, int(ttl_s)), stop_tunnel)
    t.daemon = True
    t.start()
    _timer = t


def _build_status_locked(now: Optional[float] = None) -> Dict[str, Any]:
    t = time.time() if now is None else now
    if not _is_active_locked(t):
        old_proc = _clear_state_locked()
        if old_proc is not None:
            threading.Thread(target=_terminate_proc, args=(old_proc,), daemon=True).start()
        return {
            "active": False,
            "url": "",
            "base_url": "",
            "expires_in_s": 0,
            "available": is_cloudflared_available(),
        }
    remaining = max(0, int(_expires_at - t))
    return {
        "active": True,
        "url": f"{_base_url}/?guest={_token}",
        "base_url": _base_url,
        "expires_in_s": remaining,
        "available": is_cloudflared_available(),
    }


def get_status() -> Dict[str, Any]:
    """Devuelve el estado actual del túnel temporal de invitados."""
    with _lock:
        return _build_status_locked()


def remaining_ttl_seconds() -> int:
    """Devuelve los segundos restantes si el túnel está activo, o 0."""
    with _lock:
        now = time.time()
        if not _is_active_locked(now):
            return 0
        return max(0, int(_expires_at - now))


def validate_token(candidate: str) -> bool:
    """Valida en tiempo constante el token temporal de invitado."""
    if not candidate:
        return False
    with _lock:
        if not _is_active_locked():
            return False
        return hmac.compare_digest(_token, candidate)


def start_tunnel(port: int, ttl_s: int = DEFAULT_TTL_S) -> Dict[str, Any]:
    """Inicia un Cloudflare Quick Tunnel temporal y genera un token de invitado."""
    global _proc, _base_url, _token, _expires_at
    ttl = max(10, int(ttl_s))

    with _lock:
        if _is_active_locked():
            res = _build_status_locked()
            res["ok"] = True
            return res
        old_proc = _clear_state_locked()
    if old_proc is not None:
        _terminate_proc(old_proc)

    public_override = os.environ.get("MANDO_PUBLIC_URL", "").strip().rstrip("/")
    if public_override:
        with _lock:
            _proc = None
            _base_url = public_override
            _token = secrets.token_urlsafe(16)
            _expires_at = time.time() + ttl
            _schedule_expiry_locked(ttl)
            res = _build_status_locked()
            res["ok"] = True
            return res

    cf_bin = _find_cloudflared()
    if not cf_bin:
        return {
            "ok": False,
            "active": False,
            "url": "",
            "base_url": "",
            "expires_in_s": 0,
            "error": "cloudflared no está instalado en este equipo",
            "available": False,
        }

    try:
        proc = subprocess.Popen(
            [cf_bin, "tunnel", "--no-autoupdate", "--url", f"http://127.0.0.1:{port}"],
            stdout=subprocess.PIPE,
            stderr=subprocess.STDOUT,
            text=True,
            bufsize=1,
        )
    except Exception as exc:
        return {
            "ok": False,
            "active": False,
            "url": "",
            "base_url": "",
            "expires_in_s": 0,
            "error": f"No se pudo iniciar cloudflared: {exc}",
            "available": True,
        }

    found_url: Dict[str, str] = {"url": "", "last_err": ""}
    found_event = threading.Event()

    def _drain_stdout() -> None:
        assert proc.stdout is not None
        try:
            for line in proc.stdout:
                m = _TRYCF_RE.search(line)
                if m and not found_event.is_set():
                    found_url["url"] = m.group(0)
                    found_event.set()
                elif "ERR" in line or "failed" in line.lower():
                    found_url["last_err"] = line.strip()[:180]
        except Exception:
            pass
        finally:
            if not found_event.is_set():
                found_event.set()

    reader = threading.Thread(target=_drain_stdout, daemon=True)
    reader.start()

    found_event.wait(timeout=15.0)
    url = found_url["url"]

    if not url or proc.poll() is not None:
        _terminate_proc(proc)
        err_detail = found_url["last_err"] or "Tiempo de espera agotado al crear túnel Cloudflare"
        return {
            "ok": False,
            "active": False,
            "url": "",
            "base_url": "",
            "expires_in_s": 0,
            "error": err_detail,
            "available": True,
        }

    with _lock:
        _proc = proc
        _base_url = url.rstrip("/")
        _token = secrets.token_urlsafe(16)
        _expires_at = time.time() + ttl
        _schedule_expiry_locked(ttl)
        res = _build_status_locked()
        res["ok"] = True
        return res


def stop_tunnel() -> Dict[str, Any]:
    """Detiene el túnel de invitados activo y revoca su token."""
    with _lock:
        old_proc = _clear_state_locked()
    if old_proc is not None:
        _terminate_proc(old_proc)
    return {
        "ok": True,
        "active": False,
        "url": "",
        "base_url": "",
        "expires_in_s": 0,
        "available": is_cloudflared_available(),
    }


atexit.register(stop_tunnel)
