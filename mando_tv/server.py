"""Servidor HTTP/1.1: mando web, hub Siri, SSE en tiempo real y API."""
from concurrent.futures import ThreadPoolExecutor
from http.server import BaseHTTPRequestHandler, HTTPServer
import http.cookies
import ipaddress
import json
import os
import queue
import re
import socket
import socketserver
import threading
import time
from typing import Any, Callable, Dict, List, Optional, Tuple
import urllib.parse

from . import config, discovery, guest_tunnel, lg, metrics, scenes, siri_nl, timers, xiaomi
from .config import PUERTO
from .lg import encender_lg
from .streaming import reproducir_streaming
from .xiaomi import encender_xiaomi

_cache_status: bytes = b""
_cache_status_ts: float = 0.0
_status_lock = threading.Lock()
_status_pool = ThreadPoolExecutor(max_workers=6)

_sse_lock = threading.Lock()
_sse_clients: List["queue.Queue[Tuple[str, str]]"] = []
_last_snapshot_data: Dict[str, Any] = {}
_last_snapshot_json: str = ""
_server_ip_cache: str = ""
_server_ip_ts: float = 0.0
_TAILSCALE_CGNAT = ipaddress.ip_network("100.64.0.0/10")


def _leer_web(nombre: str) -> bytes:
    with open(os.path.join(os.path.dirname(os.path.abspath(__file__)), "web", nombre), "rb") as f:
        return f.read()


def _ip_local() -> str:
    global _server_ip_cache, _server_ip_ts
    ahora = time.time()
    if _server_ip_cache and (ahora - _server_ip_ts < 60.0):
        return _server_ip_cache
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            _server_ip_cache = s.getsockname()[0]
            _server_ip_ts = ahora
            return _server_ip_cache
    except Exception:
        return _server_ip_cache or "localhost"


def _broadcast_sse(event_name: str, payload_json: str) -> None:
    with _sse_lock:
        clients = list(_sse_clients)
    for q in clients:
        try:
            q.put_nowait((event_name, payload_json))
        except queue.Full:
            # Descartar el evento más antiguo si un cliente lento acumuló backlog
            try:
                q.get_nowait()
                q.put_nowait((event_name, payload_json))
            except Exception:
                pass


def _construir_snapshot_memoria() -> Dict[str, Any]:
    """Construye un snapshot instantáneo sin bloquear red usando el estado en memoria."""
    lg_on = lg._ws_abierto(lg._sesion.ws)
    lg_st = "on" if lg_on else ("booting" if time.time() - lg._wol_ts < lg.BOOT_SEGUNDOS else "standby")
    lg_info = dict(lg._last_lg_info)
    xm_info = dict(xiaomi._info_cache)
    xm_on = bool(xm_info.get("online", False))
    xm_st = xm_info.get("state", "standby")
    lg_vol = lg_info.get("volume", 0)
    return {
        "lg_online": lg_on,
        "lg_state": lg_st,
        "lg_ip": discovery.resolver_ip_lg(),
        "lg_vol": (lg_vol if (lg_on and lg_vol is not None) else 0) if lg_info.get("vol_supported", True) else None,
        "lg_vol_max": lg_info.get("vol_max", 100),
        "lg_vol_supported": bool(lg_info.get("vol_supported", True)),
        "lg_muted": bool(lg_info.get("muted", False)) if lg_on else False,
        "lg_backlight": lg_info.get("backlight", 0) if lg_on else 0,
        "lg_audio": lg_info.get("soundOutput", "tv_speaker"),
        "lg_app": lg_info.get("foreground_app", "") if lg_on else "",
        "xiaomi_online": xm_on,
        "xiaomi_state": xm_st,
        "xiaomi_ip": discovery.resolver_ip_xiaomi(),
        "xiaomi_vol": xm_info.get("volume", 0) if xm_on else 0,
        "xiaomi_vol_max": xm_info.get("volume_max", 100),
        "xiaomi_muted": bool(xm_info.get("muted", False)) if xm_on else False,
        "xiaomi_audio_device": xm_info.get("audio_device", "speaker"),
        "xiaomi_backlight": xm_info.get("backlight", 0) if xm_on else 0,
        "timer_lg": timers.obtener_tiempo_restante_timer("lg"),
        "timer_xiaomi": timers.obtener_tiempo_restante_timer("xiaomi"),
        "server_ip": _ip_local(),
    }


def _publicar_snapshot(data: Dict[str, Any], force_sse: bool = False) -> bytes:
    global _cache_status, _cache_status_ts, _last_snapshot_data, _last_snapshot_json
    payload_str = json.dumps(data)
    payload_bytes = payload_str.encode("utf-8")
    _cache_status = payload_bytes
    _cache_status_ts = time.time()
    changed = (payload_str != _last_snapshot_json)
    _last_snapshot_data = dict(data)
    _last_snapshot_json = payload_str
    if changed or force_sse:
        _broadcast_sse("status", payload_str)
    return payload_bytes


def _on_device_state_push(_snap: Any = None) -> None:
    """Callback disparado por push SSAP de LG, cambios de Xiaomi o timers."""
    data = _construir_snapshot_memoria()
    # Preservar estado online conocido si se disparó un timer cuando LG estaba polled
    if _last_snapshot_data.get("lg_online") and not data["lg_online"]:
        if lg.estado_lg() == "on":
            data["lg_online"] = True
            data["lg_state"] = "on"
    _publicar_snapshot(data, force_sse=False)


def _consultar_estado_lg() -> Dict[str, Any]:
    lg_ip = discovery.resolver_ip_lg()
    lg_st = lg.estado_lg()
    if lg_st == "on":
        lg_info = lg.obtener_info_lg()
    else:
        lg_info = {
            "volume": 0,
            "vol_max": 100,
            "vol_supported": True,
            "muted": False,
            "backlight": 0,
            "soundOutput": lg._last_lg_info.get("soundOutput", "tv_speaker"),
        }
    lg_vol = lg_info.get("volume", 0)
    if lg_st == "on" and lg_info.get("vol_supported", True):
        vol_out = lg_vol if lg_vol is not None else 0
    elif lg_st == "on" and not lg_info.get("vol_supported", True):
        vol_out = None
    else:
        vol_out = 0
    return {
        "lg_online": lg_st == "on",
        "lg_state": lg_st,
        "lg_ip": lg_ip,
        "lg_vol": vol_out,
        "lg_vol_max": lg_info.get("vol_max", 100),
        "lg_vol_supported": bool(lg_info.get("vol_supported", True)),
        "lg_muted": bool(lg_info.get("muted", False)) if lg_st == "on" else False,
        "lg_backlight": lg_info.get("backlight", 0) if lg_st == "on" else 0,
        "lg_audio": lg_info.get("soundOutput", "tv_speaker"),
        "lg_app": lg_info.get("foreground_app", "") if lg_st == "on" else "",
    }


def _consultar_estado_xiaomi() -> Dict[str, Any]:
    xm_ip = discovery.resolver_ip_xiaomi()
    xm_info = xiaomi.estado_y_info_xiaomi()
    return {
        "xiaomi_online": xm_info.get("online", False),
        "xiaomi_state": xm_info.get("state", "standby"),
        "xiaomi_ip": xm_ip,
        "xiaomi_vol": xm_info.get("volume", 0),
        "xiaomi_vol_max": xm_info.get("volume_max", 100),
        "xiaomi_muted": bool(xm_info.get("muted", False)),
        "xiaomi_audio_device": xm_info.get("audio_device", "speaker"),
        "xiaomi_backlight": xm_info.get("backlight", 0),
    }


def _ejecutar_paralelo(fn_lg: Callable[[], Any], fn_xm: Callable[[], Any]) -> Tuple[Any, Any]:
    """Ejecuta acciones de LG y Xiaomi concurrentemente y espera ambas."""
    res: Dict[str, Any] = {"lg": False, "xm": False}

    def _run_lg():
        try:
            res["lg"] = fn_lg()
        except Exception:
            res["lg"] = False

    def _run_xm():
        try:
            res["xm"] = fn_xm()
        except Exception:
            res["xm"] = False

    t1 = threading.Thread(target=_run_lg, daemon=True)
    t2 = threading.Thread(target=_run_xm, daemon=True)
    t1.start()
    t2.start()
    limite = time.monotonic() + 10.0
    for hilo in (t1, t2):
        hilo.join(timeout=max(0.0, limite - time.monotonic()))
    return res["lg"], res["xm"]


class ThreadingHTTPServer(socketserver.ThreadingMixIn, HTTPServer):
    daemon_threads = True
    allow_reuse_address = True


class MandoHandler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def setup(self):
        super().setup()
        try:
            self.request.settimeout(10.0)
        except Exception:
            pass

    def log_message(self, format, *args):
        pass

    def _enviar_encabezados(
        self,
        tipo: str = "text/html; charset=utf-8",
        codigo: int = 200,
        longitud: int = -1,
        extra_headers: Optional[Dict[str, str]] = None,
    ):
        self.send_response(codigo)
        self.send_header("Content-Type", tipo)
        if longitud >= 0:
            self.send_header("Content-Length", str(longitud))
        has_custom_cache = bool(extra_headers and any(k.lower() == "cache-control" for k in extra_headers))
        if not has_custom_cache:
            self.send_header("Cache-Control", "no-cache, no-store, must-revalidate, max-age=0")
            self.send_header("Pragma", "no-cache")
            self.send_header("Expires", "0")
        if extra_headers:
            for k, v in extra_headers.items():
                self.send_header(k, v)
        self.end_headers()

    def _enviar_respuesta(
        self,
        contenido: bytes,
        tipo: str = "text/html; charset=utf-8",
        codigo: int = 200,
        extra_headers: Optional[Dict[str, str]] = None,
    ):
        self._enviar_encabezados(tipo=tipo, codigo=codigo, longitud=len(contenido), extra_headers=extra_headers)
        self.wfile.write(contenido)

    def _header_ci(self, nombre: str) -> str:
        hdrs = getattr(self, "headers", None) or {}
        if hasattr(hdrs, "get_all"):
            val = hdrs.get(nombre)
            if val is not None:
                return str(val)
        nl = nombre.lower()
        for k, v in hdrs.items():
            if str(k).lower() == nl:
                return str(v)
        return ""

    def _es_peticion_externa(self) -> bool:
        for h in ("cf-connecting-ip", "cf-ray", "x-forwarded-for", "x-forwarded-host", "tailscale-funnel-request"):
            if self._header_ci(h):
                return True
        peer = getattr(self, "client_address", None)
        if peer:
            ip = ipaddress.ip_address(peer[0])
            if not (ip.is_private or ip.is_loopback or ip in _TAILSCALE_CGNAT):
                return True
        raw_host = self._header_ci("host").strip()
        if not raw_host:
            return bool(peer)
        if raw_host.startswith("["):
            host = raw_host[1:].split("]", 1)[0]
        else:
            host = raw_host.split(":", 1)[0]
        host_l = host.lower()
        if host_l in ("localhost", "127.0.0.1", "::1") or host_l.endswith(".local") or host_l.endswith(".ts.net"):
            return False
        try:
            ip = ipaddress.ip_address(host_l)
            return not (ip.is_private or ip.is_loopback or ip in _TAILSCALE_CGNAT)
        except ValueError:
            return True

    def _extraer_token_invitado(self, url: urllib.parse.ParseResult) -> Tuple[str, bool]:
        qs = urllib.parse.parse_qs(url.query)
        q_tok = (qs.get("guest", [""])[0] or "").strip()
        if q_tok:
            return q_tok, True
        raw_cookie = self._header_ci("cookie")
        if raw_cookie:
            c = http.cookies.SimpleCookie()
            try:
                c.load(raw_cookie)
                if "mando_guest" in c:
                    return (c["mando_guest"].value or "").strip(), False
            except Exception:
                pass
        return "", False

    def _verificar_acceso_externo(
        self,
        url: urllib.parse.ParseResult,
        is_post: bool = False,
    ) -> Tuple[bool, Optional[Dict[str, str]]]:
        path = url.path
        # CSRF: una web ajena no puede disparar /api/*; la PWA (same-origin) y Atajos no envían cross-site.
        site = self._header_ci("sec-fetch-site").strip().lower()
        origin = self._header_ci("origin").strip().lower()
        host = self._header_ci("host").strip().lower()
        foreign = origin and origin not in ("http://" + host, "https://" + host)
        if path.startswith("/api/") and (foreign or site in ("cross-site", "same-site")):
            self._enviar_respuesta(
                json.dumps({"ok": False, "mensaje": "Petición de otro sitio bloqueada"}).encode("utf-8"),
                "application/json",
                codigo=403,
            )
            return False, None

        if not self._es_peticion_externa():
            return True, None

        if not is_post and path in ("/manifest.webmanifest", "/apple-touch-icon.png", "/icon.svg", "/favicon.ico"):
            return True, None

        if (
            path in ("/api/guest/tunnel", "/api/health")
            or path in ("/siri", "/siri.html", "/api/siri", "/api/siri/nl", "/api/shortcut")
        ):
            if path.startswith("/api/"):
                self._enviar_respuesta(
                    json.dumps({"ok": False, "mensaje": "Solo disponible desde la red Wi-Fi local"}).encode("utf-8"),
                    "application/json",
                    codigo=403,
                )
            else:
                self._enviar_respuesta(b"Acceso restringido a la red local", "text/plain; charset=utf-8", codigo=403)
            return False, None

        tok, from_query = self._extraer_token_invitado(url)
        if guest_tunnel.validate_token(tok):
            if from_query:
                ttl_rem = max(60, guest_tunnel.remaining_ttl_seconds())
                return True, {
                    "Set-Cookie": f"mando_guest={tok}; Path=/; HttpOnly; SameSite=Lax; Secure; Max-Age={ttl_rem}"
                }
            return True, None

        if path.startswith("/api/"):
            self._enviar_respuesta(
                json.dumps({"ok": False, "mensaje": "Acceso de invitado caducado o no autorizado"}).encode("utf-8"),
                "application/json",
                codigo=403,
            )
        else:
            html_403 = (
                "<!DOCTYPE html><html lang='es'><head><meta charset='UTF-8'>"
                "<meta name='viewport' content='width=device-width,initial-scale=1.0'>"
                "<title>Enlace caducado — Mando TV</title>"
                "<style>body{margin:0;min-height:100dvh;display:flex;align-items:center;justify-content:center;"
                "background:#080a0f;color:#f8fafc;font-family:-apple-system,BlinkMacSystemFont,sans-serif;padding:24px;text-align:center;}"
                ".card{max-width:340px;padding:22px;border-radius:18px;background:#121620;border:1px solid rgba(255,255,255,0.1);}"
                "h1{margin:0 0 8px;font-size:18px;}p{margin:0;font-size:14px;color:#94a3b8;line-height:1.45;}</style>"
                "</head><body><div class='card'><h1>Enlace de invitado caducado</h1>"
                "<p>Pide al anfitrión un nuevo código QR desde el mando para volver a conectarte.</p></div></body></html>"
            ).encode("utf-8")
            self._enviar_respuesta(html_403, "text/html; charset=utf-8", codigo=403)
        return False, None

    def _parse_post_params(self, query_str: str) -> Dict[str, List[str]]:
        params = urllib.parse.parse_qs(query_str)
        lengths = [v for k, v in self.headers.items() if k.lower() == "content-length"]
        length = lengths[0] if lengths else "0"
        if (len(lengths) > 1 or self._header_ci("transfer-encoding")
                or not length.isascii() or not length.isdecimal() or int(length) > 65536):
            raise ValueError
        size = int(length)
        if size:
            body = self.rfile.read(size)
            if len(body) != size:
                raise ValueError
            raw = body.decode("utf-8")
            if "application/json" in self._header_ci("content-type").lower():
                obj = json.loads(raw)
                if not isinstance(obj, dict):
                    raise ValueError
                params.update({k: [str(v)] for k, v in obj.items()})
            else:
                params.update(urllib.parse.parse_qs(raw))
        return params

    def _handle_action(self, qs: Dict[str, List[str]]) -> None:
        global _cache_status_ts
        cmd = qs.get("cmd", [""])[0]
        target = qs.get("target", ["xiaomi"])[0]
        val = qs.get("val", ["0"])[0]

        if target == "xiaomi" and cmd in ("solo_audio", "audio_sharp", "audio_tv"):
            payload = json.dumps({"ok": False, "mensaje": "Función exclusiva de LG"}).encode("utf-8")
            self._enviar_respuesta(payload, "application/json")
            return

        try:
            _noche_m = int(float(val)) if cmd == "noche" else 90
        except (ValueError, TypeError, OverflowError):
            _noche_m = 90
        _noche_lbl = f"🌙 Modo Noche (6% + {_noche_m}m)" if _noche_m > 0 else "🌙 Modo Noche (6% · Sin temp.)"
        labels = {
            "cancelar_timer": "Cancelando temporizador",
            "vol_up": "Volumen +", "vol_down": "Volumen -", "mute": "Mute",
            "ch_up": "Canal +", "ch_down": "Canal -",
            "up": "▲ Arriba", "down": "▼ Abajo", "left": "◄ Izquierda", "right": "► Derecha", "enter": "OK",
            "play_pause": "Play / Pausa", "rewind": "⏪ -10s", "fast_forward": "⏩ +10s",
            "back": "↩ Atrás", "home": "🏠 Inicio", "settings": "⚙️ Ajustes", "info": "ℹ️ Info", "source": "🔌 HDMI",
            "dia": "☀️ Modo Día (100%)", "noche": _noche_lbl,
            "cine": "🎬 Modo Cine", "juego": "🎮 Modo Juego", "descanso": "👁️ Modo Descanso", "solo_audio": "📻 Solo Audio",
            "encender": "⚡ Encendiendo...", "apagar": "🔌 Apagando...",
            "set_brillo": f"☀️ Brillo: {val}%", "set_volumen": f"🔊 Vol: {val}%",
            "smarttube": "📺 SmartTube",
            "ir_salon": "🛋️ Pasando al salón...", "ir_cuarto": "🛏️ Pasando al cuarto...",
            "audio_sharp": "📢 Barra Sharp (ARC)", "audio_tv": "📺 Altavoces TV",
        }
        if target not in ("lg", "xiaomi", "ambas") or cmd not in labels:
            self._enviar_respuesta(b'{"ok":false,"mensaje":"Orden o destino desconocido"}', "application/json", codigo=400)
            return
        mensaje = labels.get(cmd, f"{cmd.upper()}")
        payload = json.dumps({"ok": True, "mensaje": mensaje}).encode("utf-8")
        self._enviar_respuesta(payload, "application/json")

        def _run_action():
            global _cache_status_ts
            t0 = time.perf_counter()
            ok = True
            err_msg = ""
            try:
                res = self.ejecutar_comando(cmd, target, val)
                if isinstance(res, str) and res.startswith("ERROR:"):
                    ok = False
                    err_msg = res
            except Exception as exc:
                ok = False
                err_msg = str(exc)
            finally:
                _cache_status_ts = 0.0
            metrics.record_op("http", f"action:{cmd}:{target}", 0.0, (time.perf_counter() - t0) * 1000.0, ok, err_msg)
            if not ok:
                _broadcast_sse("action_error", json.dumps({"target": target, "cmd": cmd, "mensaje": err_msg or f"Fallo ejecutando {cmd}"}))

        threading.Thread(target=_run_action, daemon=True).start()

    def _handle_voice(self, qs: Dict[str, List[str]]) -> None:
        query = qs.get("q", [""])[0] or qs.get("query", [""])[0]
        platform = qs.get("platform", ["smarttube"])[0] or qs.get("plat", ["smarttube"])[0]
        target = qs.get("target", ["xiaomi"])[0]

        def _do_stream():
            reproducir_streaming(query, platform, target)

        threading.Thread(target=_do_stream, daemon=True).start()

        nombres = {
            "smarttube": "SmartTube", "youtube": "YouTube", "netflix": "Netflix",
            "prime": "Prime Video", "amazon": "Prime Video", "disney": "Disney+",
            "movistar": "Movistar Plus", "dazn": "DAZN", "spotify": "Spotify",
            "max": "Max", "hbo": "Max", "appletv": "Apple TV+", "twitch": "Twitch",
            "atresplayer": "Atresplayer", "rtve": "RTVE Play", "mitele": "Mitele",
            "stremio": "Stremio", "rakuten": "Rakuten TV",
        }
        nombre_p = nombres.get(platform.lower(), platform.capitalize())
        msg = f"▶ Buscando '{query}' en {nombre_p}" if query else f"Abriendo {nombre_p}"
        self._enviar_respuesta(json.dumps({"ok": True, "mensaje": msg}).encode("utf-8"), "application/json")

    def _handle_sse(self) -> None:
        self.close_connection = True
        self.send_response(200)
        self.send_header("Content-Type", "text/event-stream; charset=utf-8")
        self.send_header("Cache-Control", "no-cache, no-store, must-revalidate")
        self.send_header("Connection", "close")
        self.send_header("X-Accel-Buffering", "no")
        self.end_headers()

        q: "queue.Queue[Tuple[str, str]]" = queue.Queue(maxsize=16)
        with _sse_lock:
            _sse_clients.append(q)

        try:
            init_data = _last_snapshot_json or json.dumps(_construir_snapshot_memoria())
            self.wfile.write(f"event: status\ndata: {init_data}\n\n".encode("utf-8"))
            self.wfile.flush()

            while True:
                try:
                    ev_name, ev_data = q.get(timeout=15.0)
                    chunk = f"event: {ev_name}\ndata: {ev_data}\n\n".encode("utf-8")
                except queue.Empty:
                    chunk = b": ping\n\n"
                self.wfile.write(chunk)
                self.wfile.flush()
        except (BrokenPipeError, ConnectionResetError, OSError):
            pass
        finally:
            with _sse_lock:
                if q in _sse_clients:
                    _sse_clients.remove(q)

    def do_POST(self):
        url = urllib.parse.urlparse(self.path)
        try:
            ok_ext, _ = self._verificar_acceso_externo(url, is_post=True)
            if not ok_ext:
                self.close_connection = True
                return
            try:
                qs = self._parse_post_params(url.query)
            except (ValueError, RecursionError):
                self.close_connection = True
                self._enviar_respuesta(b'{"ok":false,"error":"POST invalido"}', "application/json", codigo=400)
                return
            if url.path == "/api/action":
                self._handle_action(qs)
            elif url.path == "/api/voice":
                self._handle_voice(qs)
            elif url.path == "/api/guest/tunnel":
                action = qs.get("action", [""])[0].strip().lower()
                if action not in ("start", "stop"):
                    self._enviar_respuesta(b'{"ok":false,"error":"Accion requerida"}', "application/json", codigo=400)
                    return
                res = guest_tunnel.stop_tunnel() if action == "stop" else guest_tunnel.start_tunnel(PUERTO)
                self._enviar_respuesta(json.dumps(res).encode("utf-8"), "application/json")
            else:
                self._enviar_respuesta(b"", "text/plain", codigo=404)
        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass

    def do_GET(self):
        global _cache_status, _cache_status_ts
        url = urllib.parse.urlparse(self.path)

        try:
            # No dejar bytes pendientes que HTTP/1.1 pueda leer como otra petición.
            headers = getattr(self, "headers", {})
            lengths = [v for k, v in headers.items() if k.lower() == "content-length"]
            if lengths not in ([], ["0"]) or any(k.lower() == "transfer-encoding" for k in headers):
                self.close_connection = True
                self._enviar_respuesta(b'{"ok":false,"error":"GET con cuerpo"}', "application/json",
                                       codigo=400, extra_headers={"Connection": "close"})
                return
            ok_ext, extra_hdrs = self._verificar_acceso_externo(url, is_post=False)
            if not ok_ext:
                return

            if url.path in ["/", "/index.html"]:
                self._enviar_respuesta(_leer_web("index.html"), "text/html; charset=utf-8", extra_headers=extra_hdrs)

            elif url.path == "/manifest.webmanifest":
                manifest = {
                    "name": "Mando TV — Studio",
                    "short_name": "Mando TV",
                    "start_url": "/",
                    "display": "standalone",
                    "background_color": "#080a0f",
                    "theme_color": "#080a0f",
                    "icons": [
                        {"src": "/apple-touch-icon.png", "sizes": "180x180", "type": "image/png"},
                        {"src": "/icon.svg", "sizes": "any", "type": "image/svg+xml"},
                    ],
                }
                self._enviar_respuesta(json.dumps(manifest).encode("utf-8"), "application/manifest+json; charset=utf-8")

            elif url.path == "/apple-touch-icon.png":
                self._enviar_respuesta(
                    _leer_web("apple-touch-icon.png"),
                    "image/png",
                    extra_headers={"Cache-Control": "public, max-age=86400"},
                )

            elif url.path == "/qrcode.js":
                self._enviar_respuesta(
                    _leer_web("qrcode.js"),
                    "text/javascript; charset=utf-8",
                    extra_headers={"Cache-Control": "public, max-age=86400"},
                )

            elif url.path in ("/icon.svg", "/favicon.ico"):
                self._enviar_respuesta(
                    _leer_web("icon.svg"),
                    "image/svg+xml; charset=utf-8",
                    extra_headers={"Cache-Control": "public, max-age=86400"},
                )

            elif url.path == "/api/guest/tunnel":
                self._enviar_respuesta(json.dumps(guest_tunnel.get_status()).encode("utf-8"), "application/json")

            elif url.path in ["/siri", "/siri.html"]:
                self._enviar_respuesta(_leer_web("siri.html"), "text/html; charset=utf-8")

            elif url.path == "/api/health":
                snap = metrics.get_health_snapshot()
                snap["state"] = _last_snapshot_data or _construir_snapshot_memoria()
                snap["sse_clients"] = len(_sse_clients)
                self._enviar_respuesta(json.dumps(snap).encode("utf-8"), "application/json")

            elif url.path == "/api/events":
                self._handle_sse()

            elif url.path == "/api/status":
                qs = urllib.parse.parse_qs(url.query)
                force_fresh = qs.get("fresh", ["0"])[0] in ("1", "true")
                ahora = time.time()
                if not force_fresh and ahora - _cache_status_ts < 3.0 and _cache_status:
                    self._enviar_respuesta(_cache_status, "application/json")
                    return

                adquirido = _status_lock.acquire(blocking=False)
                if not adquirido:
                    if not force_fresh and _cache_status:
                        self._enviar_respuesta(_cache_status, "application/json")
                        return
                    _status_lock.acquire()

                try:
                    if not force_fresh and time.time() - _cache_status_ts < 3.0 and _cache_status:
                        self._enviar_respuesta(_cache_status, "application/json")
                        return
                    fut_lg = _status_pool.submit(_consultar_estado_lg)
                    fut_xm = _status_pool.submit(_consultar_estado_xiaomi)
                    data: Dict[str, Any] = {}
                    deadline = time.time() + 2.5
                    try:
                        data.update(fut_lg.result(timeout=max(0.2, deadline - time.time())))
                    except Exception:
                        data.update({
                            "lg_online": False, "lg_state": "standby",
                            "lg_ip": discovery.resolver_ip_lg(),
                            "lg_vol": 0, "lg_vol_max": 100, "lg_vol_supported": True,
                            "lg_muted": False, "lg_backlight": 0, "lg_audio": "tv_speaker",
                            "lg_app": "",
                        })
                    try:
                        data.update(fut_xm.result(timeout=max(0.2, deadline - time.time())))
                    except Exception:
                        data.update({
                            "xiaomi_online": False, "xiaomi_state": "standby",
                            "xiaomi_ip": discovery.resolver_ip_xiaomi(),
                            "xiaomi_vol": 0, "xiaomi_vol_max": 100,
                            "xiaomi_muted": False, "xiaomi_audio_device": "speaker",
                            "xiaomi_backlight": 0,
                        })
                    data["timer_lg"] = timers.obtener_tiempo_restante_timer("lg")
                    data["timer_xiaomi"] = timers.obtener_tiempo_restante_timer("xiaomi")
                    data["server_ip"] = _ip_local()
                    payload_bytes = _publicar_snapshot(data, force_sse=False)
                finally:
                    _status_lock.release()

                self._enviar_respuesta(payload_bytes, "application/json")

            elif url.path == "/api/action":
                self._enviar_respuesta(b'{"ok":false,"mensaje":"Usa POST"}', "application/json",
                                       codigo=405, extra_headers={"Allow": "POST"})

            elif url.path == "/api/voice":
                qs = urllib.parse.parse_qs(url.query)
                self._handle_voice(qs)

            elif url.path == "/api/siri/nl":
                qs = urllib.parse.parse_qs(url.query)
                text = qs.get("text", [""])[0] or qs.get("q", [""])[0]
                t0 = time.perf_counter()
                parsed = siri_nl.parsear_frase_siri(text)
                respuesta_siri = self.procesar_comando_siri(
                    parsed["action"],
                    parsed["target"],
                    parsed["q"],
                    parsed["platform"],
                    parsed["val"],
                )
                exec_ms = (time.perf_counter() - t0) * 1000.0
                metrics.record_op("http", "siri_nl", 0.0, exec_ms, True)
                metrics.log_event(
                    "INFO",
                    "siri_nl",
                    "Comando natural procesado",
                    action=parsed["action"],
                    target=parsed["target"],
                    platform=parsed["platform"],
                )
                self._enviar_respuesta(respuesta_siri.encode("utf-8"), "text/plain; charset=utf-8")

            elif url.path == "/api/siri":
                qs = urllib.parse.parse_qs(url.query)
                action = qs.get("action", ["status"])[0]
                target = qs.get("target", ["ambas"])[0]
                q = qs.get("q", [""])[0] or qs.get("query", [""])[0]
                platform = qs.get("platform", ["smarttube"])[0] or qs.get("plat", ["smarttube"])[0]
                val = qs.get("val", [""])[0]

                t0 = time.perf_counter()
                respuesta_siri = self.procesar_comando_siri(action, target, q, platform, val)
                exec_ms = (time.perf_counter() - t0) * 1000.0
                client_ip = getattr(self, "client_address", ("?", 0))[0]
                metrics.record_op("http", "siri", 0.0, exec_ms, True)
                metrics.log_event(
                    "INFO",
                    "siri",
                    "Comando directo procesado",
                    client=client_ip,
                    action=action,
                    target=target,
                    exec_ms=round(exec_ms, 1),
                )
                self._enviar_respuesta(respuesta_siri.encode("utf-8"), "text/plain; charset=utf-8")

            elif url.path == "/api/acestream":
                qs = urllib.parse.parse_qs(url.query)
                ace_hash = qs.get("hash", [""])[0].strip()
                slug = qs.get("slug", [""])[0].strip()

                if not re.match(r"^[a-f0-9]{40}$", ace_hash) and not slug:
                    self._enviar_respuesta(
                        json.dumps({"ok": False, "mensaje": "Falta hash (40 hex) o slug"}).encode(),
                        "application/json",
                    )
                    return

                self._enviar_respuesta(
                    json.dumps({"ok": True, "mensaje": "Iniciando pipeline Acestream..."}).encode(),
                    "application/json",
                )

                import urllib.request as _ur
                ace_api = os.environ.get("ACESTREAM_API_HOST", "127.0.0.1")

                def _run_ace():
                    param = f"hash={ace_hash}" if ace_hash else f"slug={urllib.parse.quote(slug)}"
                    try:
                        _ur.urlopen(f"http://{ace_api}:8891/play?{param}", timeout=5)
                    except Exception as e:
                        metrics.log_event("ERROR", "acestream", "Error llamando a acestream_api", host=ace_api, error=str(e))
                        _broadcast_sse("action_error", json.dumps({
                            "target": "lg",
                            "cmd": "acestream",
                            "mensaje": f"Acestream API ({ace_api}:8891) no disponible",
                        }))

                threading.Thread(target=_run_ace, daemon=True).start()

            elif url.path == "/api/acestream/channels":
                channels_file = os.path.join(
                    os.path.dirname(os.path.dirname(os.path.abspath(__file__))),
                    "canales_acestream.json",
                )
                try:
                    with open(channels_file, encoding="utf-8") as f:
                        data = json.load(f)
                except Exception:
                    data = [
                        {"name": "MotoGP", "slug": "motogp", "icon": "🏍️"},
                        {"name": "Eurosport 1", "slug": "eurosport", "icon": "🏃"},
                        {"name": "Eurosport 2", "slug": "eurosport-2", "icon": "⛷️"},
                        {"name": "beIN Sports", "slug": "bein-sports", "icon": "⚽"},
                    ]
                self._enviar_respuesta(json.dumps(data).encode(), "application/json")

            elif url.path == "/api/acestream/search":
                qs = urllib.parse.parse_qs(url.query)
                query = qs.get("q", [""])[0].strip()
                if not query:
                    self._enviar_respuesta(json.dumps([]).encode(), "application/json")
                    return
                from . import acestream as _ace
                results = _ace.search_channels(query)
                self._enviar_respuesta(json.dumps(results).encode(), "application/json")

            elif url.path == "/api/shortcut":
                qs = urllib.parse.parse_qs(url.query)
                sid = qs.get("id", [""])[0].strip()
                safe_sid = "".join(c for c in sid if c.isalnum() or c in ("-", "_"))
                ruta = os.path.join(os.path.dirname(os.path.abspath(__file__)), "shortcuts", f"{safe_sid}.shortcut")
                if not safe_sid or not os.path.exists(ruta):
                    self.send_response(404)
                    self.send_header("Content-Length", "0")
                    self.end_headers()
                    return
                nombres_sc = {
                    "mando-tele": "Mando Tele",
                    "lg-on": "Mando salón",
                    "lg-off": "Mando apaga salón",
                    "xm-on": "Mando cuarto",
                    "xm-off": "Mando apaga cuarto",
                    "ambas-off": "Mando apaga todo",
                    "lg-noche": "Mando noche salón",
                    "xm-noche": "Mando noche cuarto",
                    "lg-sharp": "Mando barra",
                    "lg-volup": "Mando sube volumen",
                    "lg-voldown": "Mando baja volumen",
                    "ambas-pausa": "Mando pausa",
                    "ambas-status": "Mando estado",
                }
                nombre_sc = nombres_sc.get(safe_sid, safe_sid)
                fname_ascii = (nombre_sc.replace("ó", "o").replace("í", "i").replace("á", "a").replace("é", "e").replace("ú", "u")) + ".shortcut"
                fname_utf8 = urllib.parse.quote(nombre_sc + ".shortcut")
                with open(ruta, "rb") as f:
                    data_sc = f.read()
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Disposition", f'attachment; filename="{fname_ascii}"; filename*=UTF-8\'\'{fname_utf8}')
                self.send_header("Content-Length", str(len(data_sc)))
                self.send_header("Cache-Control", "no-cache")
                self.end_headers()
                self.wfile.write(data_sc)

            else:
                self.send_response(404)
                self.send_header("Content-Length", "0")
                self.end_headers()

        except (BrokenPipeError, ConnectionResetError, socket.timeout):
            pass

    def procesar_comando_siri(self, action: str, target: str, q: str, platform: str, val: str) -> str:
        """Genera respuestas en lenguaje natural hablado para Siri y despacha la acción."""
        t_norm = target.strip().lower()
        if t_norm in ["lg", "salon", "salón", "tele_salon"]:
            target = "lg"
        elif t_norm in ["xiaomi", "cuarto", "habitacion", "habitación", "tele_cuarto"]:
            target = "xiaomi"
        else:
            target = "ambas"

        disp_nombre = "la tele del salón" if target == "lg" else ("la tele del cuarto" if target == "xiaomi" else "ambas teles")

        if action == "noche":
            try:
                raw_m = float(val) if str(val).strip() != "" else 90.0
                mins = 0.0 if raw_m <= 0 else max(5.0, min(360.0, raw_m))
            except (TypeError, ValueError):
                mins = 90.0

            def _n():
                if target == "lg":
                    lg.lg_noche(mins)
                elif target == "xiaomi":
                    xiaomi.xiaomi_noche(mins)
                else:
                    _ejecutar_paralelo(lambda: lg.lg_noche(mins), lambda: xiaomi.xiaomi_noche(mins))
            threading.Thread(target=_n, daemon=True).start()
            suf_timer = f" y temporizador de {int(mins)} minutos." if mins > 0 else " sin temporizador."
            if target == "lg":
                return f"Modo Noche activado en la tele del salón. Retroiluminación al 6%{suf_timer}"
            elif target == "xiaomi":
                return f"Modo Noche activado en la tele del cuarto. Retroiluminación tenue{suf_timer}"
            else:
                return f"Modo Noche activado en ambas teles con retroiluminación al 6%{suf_timer}"

        elif action == "cancelar_timer":
            def _ct():
                if target == "lg":
                    lg.cancelar_temporizador_lg()
                elif target == "xiaomi":
                    xiaomi.cancelar_temporizador_xiaomi()
                else:
                    _ejecutar_paralelo(lg.cancelar_temporizador_lg, xiaomi.cancelar_temporizador_xiaomi)
            threading.Thread(target=_ct, daemon=True).start()
            return f"Temporizador de apagado cancelado en {disp_nombre}."

        elif action == "solo_audio":
            def _sa():
                lg.lg_solo_audio()
            threading.Thread(target=_sa, daemon=True).start()
            return "Pantalla apagada en la tele del salón dejando el sonido activo."

        elif action == "dia":
            def _d():
                if target == "lg":
                    lg.lg_dia()
                elif target == "xiaomi":
                    xiaomi.xiaomi_dia()
                else:
                    _ejecutar_paralelo(lg.lg_dia, xiaomi.xiaomi_dia)
            threading.Thread(target=_d, daemon=True).start()
            if target == "lg":
                return "Modo Día activado en la tele del salón con retroiluminación al 100%."
            elif target == "xiaomi":
                return "Modo Día activado en la tele del cuarto con retroiluminación al 100%."
            else:
                return "Modo Día activado en ambas teles al 100%."

        elif action == "cine":
            def _c():
                if target == "lg":
                    lg.lg_cine()
                elif target == "xiaomi":
                    xiaomi.xiaomi_cine()
                else:
                    _ejecutar_paralelo(lg.lg_cine, xiaomi.xiaomi_cine)
            threading.Thread(target=_c, daemon=True).start()
            return f"Modo Cine activado en {disp_nombre}."

        elif action == "juego":
            def _j():
                if target == "lg":
                    lg.lg_juego()
                elif target == "xiaomi":
                    xiaomi.xiaomi_juego()
                else:
                    _ejecutar_paralelo(lg.lg_juego, xiaomi.xiaomi_juego)
            threading.Thread(target=_j, daemon=True).start()
            return f"Modo Juego de ultra baja latencia activado en {disp_nombre}."

        elif action == "descanso":
            def _des():
                if target == "lg":
                    lg.lg_descanso()
                elif target == "xiaomi":
                    xiaomi.xiaomi_descanso()
                else:
                    _ejecutar_paralelo(lg.lg_descanso, xiaomi.xiaomi_descanso)
            threading.Thread(target=_des, daemon=True).start()
            return f"Modo Descanso Visual activado en {disp_nombre}."

        elif action == "encender":
            def _e():
                if target == "lg":
                    encender_lg()
                elif target == "xiaomi":
                    encender_xiaomi()
                else:
                    _ejecutar_paralelo(encender_lg, encender_xiaomi)
            threading.Thread(target=_e, daemon=True).start()
            if target == "lg":
                return "Tele del salón encendida."
            elif target == "xiaomi":
                return "Tele del cuarto encendida."
            else:
                return "Ambas teles encendidas."

        elif action == "apagar":
            def _a():
                if target == "lg":
                    lg.apagar_lg()
                elif target == "xiaomi":
                    xiaomi.apagar_xiaomi()
                else:
                    _ejecutar_paralelo(lg.apagar_lg, xiaomi.apagar_xiaomi)
            threading.Thread(target=_a, daemon=True).start()
            if target == "lg":
                return "Tele del salón apagada."
            elif target == "xiaomi":
                return "Tele del cuarto apagada y en modo de bajo consumo."
            else:
                return "Ambas teles apagadas."

        elif action == "volumen":
            try:
                v = max(0, min(100, int(val))) if str(val).strip() != "" else 20
            except ValueError:
                v = 20

            def _v():
                if target == "lg":
                    lg.lg_volumen(v)
                elif target == "xiaomi":
                    xiaomi.xiaomi_volumen(v, escala_porcentaje=True)
                else:
                    _ejecutar_paralelo(
                        lambda: lg.lg_volumen(v),
                        lambda: xiaomi.xiaomi_volumen(v, escala_porcentaje=True),
                    )
            threading.Thread(target=_v, daemon=True).start()
            return f"Volumen de {disp_nombre} ajustado al {v}%."

        elif action in ["silenciar", "mute"]:
            def _m():
                if target == "lg":
                    lg.lg_mute()
                elif target == "xiaomi":
                    xiaomi.xiaomi_mute()
                else:
                    _ejecutar_paralelo(lg.lg_mute, xiaomi.xiaomi_mute)
            threading.Thread(target=_m, daemon=True).start()
            return f"Silenciando {disp_nombre}."

        elif action in ["play", "play_pause", "pausa"]:
            def _pp():
                if target == "lg":
                    lg.run_lg("play_pause", {})
                elif target == "xiaomi":
                    xiaomi.xiaomi_play_pause()
                else:
                    _ejecutar_paralelo(lambda: lg.run_lg("play_pause", {}), xiaomi.xiaomi_play_pause)
            threading.Thread(target=_pp, daemon=True).start()
            return "Reproducción alternada."

        elif action in ["retroceder", "rewind"]:
            def _rw():
                if target == "lg":
                    lg.run_lg("tecla", {"tecla": "REWIND"})
                elif target == "xiaomi":
                    xiaomi.xiaomi_rewind()
                else:
                    _ejecutar_paralelo(lambda: lg.run_lg("tecla", {"tecla": "REWIND"}), xiaomi.xiaomi_rewind)
            threading.Thread(target=_rw, daemon=True).start()
            return f"Retrocediendo 10 segundos en {disp_nombre}."

        elif action in ["adelantar", "fastforward"]:
            def _ff():
                if target == "lg":
                    lg.run_lg("tecla", {"tecla": "FASTFORWARD"})
                elif target == "xiaomi":
                    xiaomi.xiaomi_fast_forward()
                else:
                    _ejecutar_paralelo(lambda: lg.run_lg("tecla", {"tecla": "FASTFORWARD"}), xiaomi.xiaomi_fast_forward)
            threading.Thread(target=_ff, daemon=True).start()
            return f"Avanzando 10 segundos en {disp_nombre}."

        elif action == "vol_up":
            def _vu():
                if target == "lg":
                    lg.run_lg("vol_up", {})
                elif target == "xiaomi":
                    xiaomi.xiaomi_vol_up()
                else:
                    _ejecutar_paralelo(lambda: lg.run_lg("vol_up", {}), xiaomi.xiaomi_vol_up)
            threading.Thread(target=_vu, daemon=True).start()
            return f"Subiendo volumen de {disp_nombre}."

        elif action == "vol_down":
            def _vd():
                if target == "lg":
                    lg.run_lg("vol_down", {})
                elif target == "xiaomi":
                    xiaomi.xiaomi_vol_down()
                else:
                    _ejecutar_paralelo(lambda: lg.run_lg("vol_down", {}), xiaomi.xiaomi_vol_down)
            threading.Thread(target=_vd, daemon=True).start()
            return f"Bajando volumen de {disp_nombre}."

        elif action == "audio_tv":
            def _at():
                if target in ["lg", "ambas"]:
                    lg.run_lg("audio_output", {"output": "tv_speaker"})
            threading.Thread(target=_at, daemon=True).start()
            return "Audio cambiado a los altavoces de la tele del salón."

        elif action == "audio_sharp":
            def _as():
                if target in ["lg", "ambas"]:
                    lg.run_lg("audio_output", {"output": "external_arc"})
            threading.Thread(target=_as, daemon=True).start()
            return "Audio cambiado a la barra de sonido Sharp."

        elif action in ["ver", "buscar", "poner", "reproducir", "canal"]:
            from .streaming import resolver_canal_o_plataforma
            es_canal_tv, _, platform, _ = resolver_canal_o_plataforma(q, platform)

            nombres = {
                "smarttube": "SmartTube", "youtube": "YouTube", "netflix": "Netflix",
                "prime": "Prime Video", "amazon": "Prime Video", "disney": "Disney+",
                "movistar": "Movistar Plus", "dazn": "DAZN", "spotify": "Spotify",
                "max": "Max", "hbo": "Max", "appletv": "Apple TV+", "twitch": "Twitch",
                "atresplayer": "Atresplayer", "rtve": "RTVE Play", "mitele": "Mitele",
                "stremio": "Stremio", "rakuten": "Rakuten TV",
            }
            nombre_p = nombres.get(platform.lower(), platform.capitalize())

            def _v():
                reproducir_streaming(q, platform, target)
            threading.Thread(target=_v, daemon=True).start()
            lugar = f" en {disp_nombre}" if target != "ambas" else ""
            if es_canal_tv and q:
                return f"Poniendo {q} en Movistar Plus{lugar}."
            elif q:
                return f"Poniendo {q} en {nombre_p}{lugar}."
            else:
                return f"Abriendo {nombre_p}{lugar}."

        elif action == "status":
            lg_on = discovery.puerto_abierto(discovery.resolver_ip_lg(), 3000, timeout=0.15)
            xm_on = xiaomi.estado_y_info_xiaomi().get("state") == "on"
            lg_str = "encendida" if lg_on else "en espera"
            xm_str = "encendida" if xm_on else "en espera"
            return f"Estado actual: la tele del salón está {lg_str} y la tele del cuarto está {xm_str}."

        else:
            return "Comando de voz recibido."

    def _run_target(self, target: str, fn_lg: Optional[Callable[[], Any]], fn_xm: Optional[Callable[[], Any]]) -> bool:
        if target == "ambas" and fn_lg and fn_xm:
            ok_lg, ok_xm = _ejecutar_paralelo(fn_lg, fn_xm)
            return bool(ok_lg is not False and ok_xm is not False)
        if target in ["lg", "ambas"] and fn_lg:
            return fn_lg() is not False
        if target in ["xiaomi", "ambas"] and fn_xm:
            return fn_xm() is not False
        return True

    def ejecutar_comando(self, cmd: str, target: str, val: str = "0") -> str:
        if cmd == "ir_salon":
            return scenes.ir_salon()

        elif cmd == "ir_cuarto":
            return scenes.ir_cuarto()

        elif cmd == "encender":
            if not self._run_target(target, encender_lg, encender_xiaomi):
                return "ERROR: Encendido sin confirmar"
            return "Encendido enviado"

        elif cmd == "apagar":
            self._run_target(target, lg.apagar_lg, xiaomi.apagar_xiaomi)
            return "Apagado enviado"

        elif cmd == "set_brillo":
            try:
                v = max(0, min(100, int(val)))
            except ValueError:
                v = 50
            self._run_target(
                target,
                lambda: lg.run_lg("ajustes", {
                    "category": "picture",
                    "settings": {"backlight": str(v)},
                    "mensaje": f"Retroiluminación: {v}%",
                }),
                lambda: xiaomi.despachar_brillo(v),
            )
            return f"☀️ Retroiluminación: {v}%"

        elif cmd == "set_volumen":
            try:
                v = max(0, min(100, int(val)))
            except ValueError:
                v = 15
            ok = self._run_target(
                target,
                lambda: lg.lg_volumen(v),
                lambda: xiaomi.despachar_volumen(v),
            )
            if not ok and target == "lg" and not lg._last_lg_info.get("vol_supported", True):
                return "ERROR: Barra ARC no admite volumen absoluto; usa + / -"
            return f"🔊 Volumen: {v}%"

        elif cmd == "noche":
            try:
                raw_mins = float(val)
                mins = 0.0 if raw_mins <= 0 else max(5.0, min(360.0, raw_mins))
            except (ValueError, TypeError):
                mins = 90.0
            suf = f"+ {int(mins)}m" if mins > 0 else "sin temp."
            if target == "lg":
                lg.lg_noche(mins)
                return f"🌙 LG: Modo Noche (6% {suf})"
            elif target == "xiaomi":
                xiaomi.xiaomi_noche(mins)
                return f"🌙 Xiaomi: Modo Noche (6% {suf})"
            else:
                _ejecutar_paralelo(lambda: lg.lg_noche(mins), lambda: xiaomi.xiaomi_noche(mins))
                return f"🌙 Ambas: Modo Noche (6% {suf})"

        elif cmd == "cine":
            if target == "lg":
                lg.lg_cine()
                return "🎬 LG: Filmmaker Mode D65"
            elif target == "xiaomi":
                xiaomi.xiaomi_cine()
                return "🎬 Xiaomi: Modo Película"
            else:
                _ejecutar_paralelo(lg.lg_cine, xiaomi.xiaomi_cine)
                return "🎬 Ambas: Modo Cine"

        elif cmd == "juego":
            if target == "lg":
                lg.lg_juego()
                return "🎮 LG: Modo Juego (~9ms)"
            elif target == "xiaomi":
                xiaomi.xiaomi_juego()
                return "🎮 Xiaomi: Modo Juego"
            else:
                _ejecutar_paralelo(lg.lg_juego, xiaomi.xiaomi_juego)
                return "🎮 Ambas: Modo Juego"

        elif cmd == "descanso":
            if target == "lg":
                lg.lg_descanso()
                return "👁️ LG: Modo Descanso Visual"
            elif target == "xiaomi":
                xiaomi.xiaomi_descanso()
                return "👁️ Xiaomi: Modo Descanso Visual"
            else:
                _ejecutar_paralelo(lg.lg_descanso, xiaomi.xiaomi_descanso)
                return "👁️ Ambas: Modo Descanso Visual"

        elif cmd == "dia":
            if target == "lg":
                lg.lg_dia()
                return "☀️ LG: Modo Día (100%)"
            elif target == "xiaomi":
                xiaomi.xiaomi_dia()
                return "☀️ Xiaomi: Modo Día (100%)"
            else:
                _ejecutar_paralelo(lg.lg_dia, xiaomi.xiaomi_dia)
                return "☀️ Ambas: Modo Día"

        elif cmd == "solo_audio":
            if target in ["lg", "ambas"]:
                lg.lg_solo_audio()
            return "📻 Solo Audio activado"

        elif cmd == "audio_sharp":
            if target in ["lg", "ambas"]:
                lg.run_lg("audio_output", {"output": "external_arc"})
            return "📢 Audio: Barra Sharp (HDMI ARC)"

        elif cmd == "audio_tv":
            if target in ["lg", "ambas"]:
                lg.run_lg("audio_output", {"output": "tv_speaker"})
            return "📺 Audio: Altavoces TV"

        elif cmd == "cancelar_timer":
            if target == "lg":
                lg.cancelar_temporizador_lg()
            elif target == "xiaomi":
                xiaomi.cancelar_temporizador_xiaomi()
            else:
                _ejecutar_paralelo(lg.cancelar_temporizador_lg, xiaomi.cancelar_temporizador_xiaomi)
            return "⏱️ Temporizador cancelado"

        elif cmd in ["up", "down", "left", "right", "enter"]:
            mapping_lg = {"up": "UP", "down": "DOWN", "left": "LEFT", "right": "RIGHT", "enter": "ENTER"}
            mapping_xm = {"up": "19", "down": "20", "left": "21", "right": "22", "enter": "23"}
            self._run_target(
                target,
                lambda: lg.run_lg("tecla", {"tecla": mapping_lg[cmd]}),
                lambda: xiaomi.despachar_tecla(cmd, f"input keyevent {mapping_xm[cmd]}"),
            )
            return f"Tecla: {cmd.upper()}"

        elif cmd == "vol_up":
            self._run_target(
                target,
                lambda: lg.run_lg("vol_up", {}),
                lambda: xiaomi.despachar_tecla("vol_up", "cmd media_session volume --show --stream 3 --adj raise"),
            )
            return "Volumen +"
        elif cmd == "vol_down":
            self._run_target(
                target,
                lambda: lg.run_lg("vol_down", {}),
                lambda: xiaomi.despachar_tecla("vol_down", "cmd media_session volume --show --stream 3 --adj lower"),
            )
            return "Volumen -"
        elif cmd == "ch_up":
            self._run_target(
                target,
                lambda: lg.run_lg("tecla", {"tecla": "CHANNELUP"}),
                lambda: xiaomi.despachar_tecla("ch_up", "input keyevent 166"),
            )
            return "Canal +"
        elif cmd == "ch_down":
            self._run_target(
                target,
                lambda: lg.run_lg("tecla", {"tecla": "CHANNELDOWN"}),
                lambda: xiaomi.despachar_tecla("ch_down", "input keyevent 167"),
            )
            return "Canal -"
        elif cmd == "mute":
            self._run_target(
                target,
                lg.lg_mute,
                lambda: xiaomi.despachar_tecla("mute", "input keyevent 164"),
            )
            return "Silenciar (Mute)"

        elif cmd == "play_pause":
            self._run_target(
                target,
                lambda: lg.run_lg("play_pause", {}),
                lambda: xiaomi.despachar_tecla("play_pause", "cmd media_session dispatch play-pause"),
            )
            return "Play / Pausa"
        elif cmd == "rewind":
            self._run_target(
                target,
                lambda: lg.run_lg("tecla", {"tecla": "REWIND"}),
                lambda: xiaomi.despachar_tecla("rewind", "cmd media_session dispatch rewind"),
            )
            return "Rebobinar -10s"
        elif cmd == "fast_forward":
            self._run_target(
                target,
                lambda: lg.run_lg("tecla", {"tecla": "FASTFORWARD"}),
                lambda: xiaomi.despachar_tecla("fast_forward", "cmd media_session dispatch fast-forward"),
            )
            return "Avanzar +10s"

        elif cmd == "back":
            self._run_target(
                target,
                lambda: lg.run_lg("tecla", {"tecla": "BACK"}),
                lambda: xiaomi.despachar_tecla("back", "input keyevent 4"),
            )
            return "Atrás"
        elif cmd == "home":
            self._run_target(
                target,
                lambda: lg.run_lg("tecla", {"tecla": "HOME"}),
                lambda: xiaomi.despachar_tecla("home", "input keyevent 3"),
            )
            return "Inicio (Home)"
        elif cmd == "settings":
            self._run_target(
                target,
                lambda: lg.run_lg("tecla", {"tecla": "MENU"}),
                lambda: xiaomi.despachar_tecla("settings", "input keyevent 176 || input keyevent 82"),
            )
            return "Ajustes"
        elif cmd == "source":
            self._run_target(
                target,
                lambda: lg.run_lg("tecla", {"tecla": "INPUT"}),
                lambda: xiaomi.despachar_tecla("source", "input keyevent 178"),
            )
            return "Entrada HDMI / Source"
        elif cmd == "info":
            self._run_target(
                target,
                lambda: lg.run_lg("tecla", {"tecla": "INFO"}),
                lambda: xiaomi.despachar_tecla("info", "input keyevent 165"),
            )
            return "Info"

        elif cmd == "smarttube":
            reproducir_streaming("", "smarttube", target)
            return "Lanzando SmartTube"

        return f"Comando '{cmd}' ejecutado"


def _background_monitor():
    """
    Monitor en segundo plano:
    1. Restaura temporizadores activos y registra listeners de estado push/SSE.
    2. Mantiene viva la conexión SSAP (LG) y ADB (Xiaomi).
    3. Detecta transiciones standby -> ON en LG y desvía TDT.
    """
    lg.registrar_listener_estado(_on_device_state_push)
    xiaomi.registrar_listener_estado(_on_device_state_push)
    timers.registrar_listener_timer(_on_device_state_push)
    timers.restaurar_timers({
        "lg": lg.apagar_lg,
        "xiaomi": xiaomi.apagar_xiaomi_si_despierta,
    })

    try:
        lg.precalentar()
        xiaomi.conectar_adb_xiaomi()
    except Exception:
        pass

    ultimo_estado_lg = lg.estado_lg()
    contador_ciclos = 0

    while True:
        time.sleep(3)
        contador_ciclos += 1

        if contador_ciclos % 20 == 0:
            try:
                xiaomi.conectar_adb_xiaomi()
            except Exception:
                pass

        # Mantener snapshot actualizado de Xiaomi solo si idle y con backoff en standby
        try:
            xm_idle = (time.time() - xiaomi._last_interactive_ts) > 1.5
            xm_online = xiaomi._info_cache.get("online", False)
            if xm_idle and (xm_online or contador_ciclos % 3 == 0):
                xm_data = _consultar_estado_xiaomi()
                lg_data = _consultar_estado_lg() if (lg._ws_abierto(lg._sesion.ws) or contador_ciclos % 2 == 0) else {
                    "lg_online": lg.estado_lg() == "on",
                    "lg_state": lg.estado_lg(),
                    "lg_ip": discovery.resolver_ip_lg(),
                    "lg_vol": lg._last_lg_info.get("volume", 0) if lg._last_lg_info.get("vol_supported", True) else None,
                    "lg_vol_max": lg._last_lg_info.get("vol_max", 100),
                    "lg_vol_supported": bool(lg._last_lg_info.get("vol_supported", True)),
                    "lg_muted": bool(lg._last_lg_info.get("muted", False)),
                    "lg_backlight": lg._last_lg_info.get("backlight", 0),
                    "lg_audio": lg._last_lg_info.get("soundOutput", "tv_speaker"),
                    "lg_app": lg._last_lg_info.get("foreground_app", ""),
                }
                merged = {}
                merged.update(lg_data)
                merged.update(xm_data)
                merged["timer_lg"] = timers.obtener_tiempo_restante_timer("lg")
                merged["timer_xiaomi"] = timers.obtener_tiempo_restante_timer("xiaomi")
                merged["server_ip"] = _ip_local()
                _publicar_snapshot(merged, force_sse=False)
        except Exception:
            pass

        # Centinela Anti-TDT + precalentamiento SSAP para LG
        try:
            estado_actual = lg.estado_lg()
            if ultimo_estado_lg in ("standby", "booting") and estado_actual == "on":
                lg.precalentar()
                threading.Thread(
                    target=lg.redirigir_si_tdt,
                    args=("com.telefonica.app.nux", 15.0),
                    name="lg-anti-tdt-auto",
                    daemon=True,
                ).start()
            elif estado_actual == "on" and not lg._ws_abierto(lg._sesion.ws):
                lg.precalentar()
            ultimo_estado_lg = estado_actual
        except Exception:
            pass


def iniciar_servidor():
    server = ThreadingHTTPServer(("0.0.0.0", PUERTO), MandoHandler)
    threading.Thread(target=_background_monitor, daemon=True, name="bg-monitor").start()
    print(f"\n{'='*70}")
    print(" 🎛️  MANDO UNIVERSAL & HUB SIRI EN LÍNEA (iPhone 16 Calibrado)")
    print(f"{'='*70}")
    print(f"  • Mando Móvil:       http://{_ip_local()}:{PUERTO}")
    print(f"  • Hub Atajos Siri:   http://{_ip_local()}:{PUERTO}/siri")
    print(f"  • Webhook Siri API:  http://{_ip_local()}:{PUERTO}/api/siri")
    print(f"  • Salud & Métricas:  http://{_ip_local()}:{PUERTO}/api/health")
    print(f"{'='*70}\n")
    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\n[!] Deteniendo servidor...")
        server.server_close()


if __name__ == "__main__":
    iniciar_servidor()
