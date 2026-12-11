"""Control de la LG webOS (SSAP demultiplexado por WebSocket + puntero persistente)."""
import asyncio
import json
import os
import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional
from .config import Color, IP_LG, LG_CONFIG_PATH, MAC_LG
from .wol import enviar_wol
from . import discovery, metrics, timers

_wol_ts = 0.0
BOOT_SEGUNDOS = 60  # tiempo máximo que se considera "arrancando" tras un WoL

_anti_tdt_lock = threading.Lock()
_anti_tdt_last_ts = 0.0
_ANTI_TDT_COOLDOWN = 25.0

_state_listeners_lock = threading.Lock()
_state_listeners: List[Callable[[Dict[str, Any]], None]] = []

_last_lg_info: Dict[str, Any] = {
    "volume": 0,
    "vol_max": 100,
    "vol_supported": True,
    "muted": False,
    "backlight": 0,
    "soundOutput": "tv_speaker",
    "foreground_app": "",
}
_last_backlight_ts: float = 0.0
_lg_paused: bool = False


def registrar_listener_estado(cb: Callable[[Dict[str, Any]], None]) -> None:
    """Registra un callback invocado cuando llegan actualizaciones push SSAP."""
    with _state_listeners_lock:
        if cb not in _state_listeners:
            _state_listeners.append(cb)


def _notificar_estado() -> None:
    snap = dict(_last_lg_info)
    with _state_listeners_lock:
        listeners = list(_state_listeners)
    for cb in listeners:
        try:
            cb(snap)
        except Exception:
            pass


def puerto_abierto(ip: str, puerto: int, timeout: float = 0.3) -> bool:
    return discovery.puerto_abierto(ip, puerto, timeout=timeout)


def estado_lg() -> str:
    """'on' (SSAP accesible), 'booting' (WoL reciente sin respuesta aún) o 'standby'."""
    ip = discovery.resolver_ip_lg()
    if puerto_abierto(ip, 3000):
        return "on"
    return "booting" if time.time() - _wol_ts < BOOT_SEGUNDOS else "standby"


def esperar_lg(timeout: float = 45.0) -> bool:
    """Bloquea hasta que la LG acepte conexiones SSAP (tras encenderla por WoL)."""
    fin = time.time() + timeout
    while time.time() < fin:
        ip = discovery.resolver_ip_lg()
        if puerto_abierto(ip, 3000):
            return True
        time.sleep(0.5)
    return False


def redirigir_si_tdt(destino: str = "com.telefonica.app.nux", max_espera: float = 20.0) -> bool:
    """
    Comprueba si la LG está en TDT (com.webos.app.livetv) o sin app y la redirige
    automáticamente a Movistar Plus ('com.telefonica.app.nux') o al Home ('home').
    Protegido con cooldown para evitar disparos duplicados.
    """
    global _anti_tdt_last_ts
    with _anti_tdt_lock:
        ahora = time.time()
        if ahora - _anti_tdt_last_ts < _ANTI_TDT_COOLDOWN:
            return True
        _anti_tdt_last_ts = ahora

    fin = time.time() + max_espera
    while time.time() < fin:
        ip = discovery.resolver_ip_lg()
        if puerto_abierto(ip, 3000):
            break
        time.sleep(0.5)
    else:
        return False

    time.sleep(1.0)
    app_actual = run_lg("status")
    apps_tdt = {"com.webos.app.livetv", "com.webos.app.tv", "", "None", "Desconocida"}
    if app_actual in apps_tdt:
        print(
            f"{Color.CYAN}[*] LG 65\": Detectado arranque en TDT ({app_actual}). "
            f"Redirigiendo automáticamente a {destino}...{Color.END}"
        )
        if destino == "home":
            ok = run_lg("tecla", {"tecla": "HOME"})
        else:
            ok = run_lg("app", {"id": destino})
        if ok:
            print(f"{Color.GREEN}[✓] LG 65\": Redirección completada con éxito (fuera de TDT).{Color.END}")
        return bool(ok)
    return True


def encender_lg(auto_redirect_tdt: bool = True) -> bool:
    """Despierta la televisión LG 65\" webOS mediante Wake-on-LAN y desvía la TDT si arranca en ella."""
    global _wol_ts
    _wol_ts = time.time()
    ip = discovery.resolver_ip_lg()
    print(f"{Color.CYAN}[*] Enviando señal Wake-on-LAN a LG 65\" ({MAC_LG} / {ip})...{Color.END}")
    ok = enviar_wol(MAC_LG, ip_destino=ip)
    if ok:
        print(f"{Color.GREEN}[✓] Señal WoL enviada con éxito a LG 65\".{Color.END}")
        if auto_redirect_tdt:
            def _async_guard():
                try:
                    redirigir_si_tdt()
                except Exception as ex:
                    print(f"{Color.YELLOW}[!] Error en auto-redirección anti-TDT: {ex}{Color.END}")
            threading.Thread(target=_async_guard, name="lg-anti-tdt-guard", daemon=True).start()
    return ok


def cargar_config_lg() -> Dict[str, Any]:
    ruta = LG_CONFIG_PATH
    if os.path.exists(ruta):
        try:
            with open(ruta, "r", encoding="utf-8") as f:
                return json.load(f)
        except Exception:
            pass
    return {"ip": IP_LG, "client_key": ""}


def _guardar_client_key(ip: str, client_key: str) -> None:
    """Persiste de forma atómica la client-key si cambió o faltaba."""
    if not client_key:
        return
    ruta = LG_CONFIG_PATH
    actual = cargar_config_lg()
    if actual.get("client_key") == client_key and actual.get("ip") == ip:
        return
    try:
        parent = os.path.dirname(ruta)
        if parent:
            os.makedirs(parent, exist_ok=True)
        datos = dict(actual)
        datos["ip"] = ip or datos.get("ip", IP_LG)
        datos["client_key"] = client_key
        tmp = "{}.{}.tmp".format(ruta, threading.get_ident())
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(datos, f, indent=2)
        os.replace(tmp, ruta)
        metrics.log_event("INFO", "lg", "client-key persistida", path=ruta)
    except Exception as exc:
        metrics.log_event("WARN", "lg", "No se pudo guardar client-key", error=str(exc))


PERMISOS = [
    "LAUNCH", "LAUNCH_WEBAPP", "APP_TO_APP", "CLOSE", "TEST_OPEN", "TEST_PROTECTED",
    "CONTROL_AUDIO", "CONTROL_DISPLAY", "CONTROL_INPUT_JOYSTICK", "CONTROL_INPUT_MEDIA_RECORDING",
    "CONTROL_INPUT_MEDIA_PLAYBACK", "CONTROL_INPUT_TV", "CONTROL_POWER", "CONTROL_TV_SCREEN",
    "CONTROL_TV_STANBY", "CONTROL_MOUSE_AND_KEYBOARD", "CONTROL_INPUT_TEXT",
    "READ_APP_STATUS", "READ_CURRENT_CHANNEL", "READ_INPUT_DEVICE_LIST", "READ_NETWORK_STATE",
    "READ_RUNNING_APPS", "READ_TV_CHANNEL_LIST", "READ_POWER_STATE", "READ_COUNTRY_INFO",
    "READ_SETTINGS", "READ_INSTALLED_APPS", "WRITE_NOTIFICATION_TOAST", "WRITE_NOTIFICATION_ALERT",
]

MANIFEST = {
    "manifestVersion": 1,
    "appVersion": "1.1",
    "permissions": PERMISOS,
    "signed": {
        "created": "20140509",
        "appId": "com.lge.test",
        "vendorId": "com.lge",
        "localizedAppNames": {"": "LG Remote App"},
        "localizedVendorNames": {"": "LG Electronics"},
        "permissions": PERMISOS,
        "serial": "2f930e2d2cfe083771f68e4fe54be0a1",
    },
}

TECLAS_PUNTERO = {
    "UP", "DOWN", "LEFT", "RIGHT", "ENTER", "BACK", "EXIT", "MENU", "HOME", "INFO",
    "CHANNELUP", "CHANNELDOWN", "VOLUMEUP", "VOLUMEDOWN", "MUTE",
    "RED", "GREEN", "YELLOW", "BLUE",
}

TECLAS_SSAP = {
    "INPUT": ("ssap://system.launcher/open", {"id": "com.webos.app.inputpicker"}),
    "PLAY": ("ssap://media.controls/play", None),
    "PAUSE": ("ssap://media.controls/pause", None),
    "REWIND": ("ssap://media.controls/rewind", None),
    "FASTFORWARD": ("ssap://media.controls/fastForward", None),
}

_loop_bg: Optional[asyncio.AbstractEventLoop] = None
_loop_lock = threading.Lock()


def _loop() -> asyncio.AbstractEventLoop:
    """Bucle asyncio en segundo plano que mantiene viva la conexión con la LG."""
    global _loop_bg
    with _loop_lock:
        if _loop_bg is None:
            _loop_bg = asyncio.new_event_loop()
            threading.Thread(target=_loop_bg.run_forever, name="lg-loop", daemon=True).start()
    return _loop_bg


def _ws_abierto(ws) -> bool:
    """Comprueba si un WebSocket (websockets <=12 o >=13) sigue abierto."""
    if ws is None:
        return False
    closed = getattr(ws, "closed", None)
    if closed is not None:
        return not closed
    state = getattr(ws, "state", None)
    if state is not None:
        return getattr(state, "name", "") == "OPEN"
    return True


def _parsear_volumen_lg(payload: Dict[str, Any]) -> Dict[str, Any]:
    """Parsea volumeStatus/payload de webOS incluyendo manejo de ARC/CEC (-1)."""
    vs = payload.get("volumeStatus") or payload or {}
    raw_vol = vs.get("volume", payload.get("volume"))
    try:
        max_vol = int(vs.get("maxVolume") or 100)
    except (TypeError, ValueError):
        max_vol = 100
    muted = bool(vs.get("muteStatus", vs.get("muted", False)))
    adjust = bool(vs.get("adjustVolume", True))
    sound_out = vs.get("soundOutput", payload.get("soundOutput", _last_lg_info.get("soundOutput", "tv_speaker")))

    vol: Optional[int]
    vol_supported = adjust
    if raw_vol is None:
        vol = _last_lg_info.get("volume", 0)
    else:
        try:
            raw_int = int(raw_vol)
        except (TypeError, ValueError):
            raw_int = -1
        if raw_int < 0:
            vol = None
            vol_supported = False
        else:
            vol = max(0, min(100, round((raw_int * 100) / max_vol))) if max_vol > 0 else raw_int

    return {
        "volume": vol,
        "vol_max": max_vol,
        "vol_supported": vol_supported,
        "muted": muted,
        "soundOutput": sound_out,
    }


class _Sesion:
    """Conexión SSAP demultiplexada + suscripciones push + socket de puntero persistente."""

    def __init__(self):
        self.ws = None
        self.ptr = None
        self._ptr_dirty: bool = False
        self._sub_vol_ok: bool = False
        self._sub_app_ok: bool = False
        self._foreground_app: str = ""
        self._pending: Dict[str, asyncio.Future] = {}
        self._reader_task: Optional[asyncio.Task] = None
        self._connect_lock: Optional[asyncio.Lock] = None
        self._ptr_lock: Optional[asyncio.Lock] = None

    def _ensure_locks(self) -> None:
        if self._connect_lock is None:
            self._connect_lock = asyncio.Lock()
        if self._ptr_lock is None:
            self._ptr_lock = asyncio.Lock()

    async def cerrar_ws(self) -> None:
        reader = self._reader_task
        self._reader_task = None
        if reader is not None and not reader.done() and reader is not asyncio.current_task():
            reader.cancel()
        ws = self.ws
        self.ws = None
        self._sub_vol_ok = False
        self._sub_app_ok = False
        for fut in list(self._pending.values()):
            if not fut.done():
                fut.set_exception(ConnectionError("SSAP WebSocket cerrado"))
        self._pending.clear()
        if ws is not None:
            try:
                await ws.close()
            except Exception:
                pass

    async def cerrar_ptr(self) -> None:
        ptr = self.ptr
        self.ptr = None
        self._ptr_dirty = False
        if ptr is not None:
            try:
                await ptr.close()
            except Exception:
                pass

    async def cerrar(self) -> None:
        await self.cerrar_ptr()
        await self.cerrar_ws()

    async def _reader_loop(self, ws) -> None:
        global _lg_paused
        try:
            while True:
                raw = await ws.recv()
                msg = json.loads(raw)
                mid = msg.get("id")
                mtype = msg.get("type")
                payload = msg.get("payload") or {}

                if mid == "sub_vol":
                    if mtype != "error":
                        parsed = _parsear_volumen_lg(payload)
                        _last_lg_info.update(parsed)
                        self._sub_vol_ok = True
                        _notificar_estado()
                    continue

                if mid == "sub_app":
                    if mtype != "error":
                        app_id = payload.get("appId", "")
                        self._sub_app_ok = True
                        if app_id != self._foreground_app:
                            self._foreground_app = app_id
                            _last_lg_info["foreground_app"] = app_id
                            self._ptr_dirty = True
                            if app_id:
                                _lg_paused = False
                            _notificar_estado()
                    continue

                fut = self._pending.get(mid)
                if fut is not None and not fut.done():
                    fut.set_result(msg)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            for fut in list(self._pending.values()):
                if not fut.done():
                    fut.set_exception(exc)
            self._pending.clear()
        finally:
            if self.ws is ws:
                self.ws = None
                self._sub_vol_ok = False
                self._sub_app_ok = False

    async def conectar(self) -> None:
        import websockets
        self._ensure_locks()
        async with self._connect_lock:
            if _ws_abierto(self.ws):
                return
            await self.cerrar_ws()
            ip = discovery.resolver_ip_lg()
            cfg = cargar_config_lg()
            ws = await websockets.connect(
                f"ws://{ip}:3000/",
                ping_interval=15,
                ping_timeout=6,
                open_timeout=3.0,
            )
            await ws.send(json.dumps({
                "type": "register",
                "id": "reg",
                "payload": {
                    "forcePairing": False,
                    "pairingType": "PROMPT",
                    "client-key": cfg.get("client_key"),
                    "manifest": MANIFEST,
                },
            }))
            while True:
                msg = json.loads(await asyncio.wait_for(ws.recv(), 10.0))
                if msg.get("type") == "registered":
                    new_key = (msg.get("payload") or {}).get("client-key", "")
                    _guardar_client_key(ip, new_key)
                    break
                if msg.get("type") == "error":
                    await ws.close()
                    raise RuntimeError(msg.get("error"))

            self.ws = ws
            self._reader_task = asyncio.ensure_future(self._reader_loop(ws))
            # Suscripciones push nativas para eliminar polling de volumen y app
            await ws.send(json.dumps({"type": "subscribe", "id": "sub_vol", "uri": "ssap://audio/getVolume"}))
            await ws.send(json.dumps({"type": "subscribe", "id": "sub_app", "uri": "ssap://com.webos.applicationManager/getForegroundAppInfo"}))

    async def req(self, uri: str, payload: Optional[Dict[str, Any]] = None, timeout: float = 3.0) -> Dict[str, Any]:
        if not _ws_abierto(self.ws):
            await self.conectar()
        rid = uuid.uuid4().hex[:8]
        loop = asyncio.get_event_loop()
        fut = loop.create_future()
        self._pending[rid] = fut
        msg: Dict[str, Any] = {"type": "request", "id": rid, "uri": uri}
        if payload:
            msg["payload"] = payload
        try:
            await self.ws.send(json.dumps(msg))
            return await asyncio.wait_for(fut, timeout)
        finally:
            self._pending.pop(rid, None)

    async def _asegurar_ptr(self):
        import websockets
        if self.ptr is not None and (not _ws_abierto(self.ptr) or self._ptr_dirty):
            await self.cerrar_ptr()
        if self.ptr is None:
            r = await self.req("ssap://com.webos.service.networkinput/getPointerInputSocket")
            sock = (r.get("payload") or {}).get("socketPath")
            if not sock:
                raise RuntimeError(r.get("error") or "sin socket de puntero")
            self.ptr = await websockets.connect(sock, ping_interval=None, open_timeout=3.0)
            self._ptr_dirty = False

    async def boton(self, nombre: str) -> None:
        self._ensure_locks()
        async with self._ptr_lock:
            await self._asegurar_ptr()
            frame = f"type:button\nname:{nombre}\n\n"
            try:
                await self.ptr.send(frame)
            except Exception:
                await self.cerrar_ptr()
                await self._asegurar_ptr()
                await self.ptr.send(frame)


_sesion = _Sesion()


def _silenciar_futuro(fut) -> None:
    try:
        fut.exception()
    except Exception:
        pass


def run_lg(accion: str, payload: Optional[Dict[str, Any]] = None):
    """Helper síncrono: despacha a _loop_bg sin crear event loop temporal."""
    p = payload or {}
    t0 = time.perf_counter()
    fut = asyncio.run_coroutine_threadsafe(
        _con_reintento(lambda: _ejecutar(accion, p)), _loop()
    )
    try:
        res = fut.result(timeout=8.0)
        exec_ms = (time.perf_counter() - t0) * 1000.0
        metrics.record_op("lg", accion, 0.0, exec_ms, bool(res))
        return res
    except Exception as e:
        exec_ms = (time.perf_counter() - t0) * 1000.0
        err_str = f"{type(e).__name__} {e}".strip()
        metrics.record_op("lg", accion, 0.0, exec_ms, False, err_str)
        print(f"{Color.YELLOW}[!] LG 65\" ({discovery.resolver_ip_lg()}): {accion} falló: {err_str}{Color.END}")
        return False


async def _con_reintento(fn):
    """Ejecuta fn(); si el WebSocket SSAP cayó, reconecta y reintenta una vez."""
    try:
        return await fn()
    except Exception:
        if not _ws_abierto(_sesion.ws):
            await _sesion.cerrar_ws()
        else:
            await _sesion.cerrar()
        return await fn()


async def _alerta_con_ajuste(mensaje: str, categoria: str, ajustes: Dict[str, Any]):
    """Aplica ajustes de sistema mediante una alerta con onclose (Luna) y la cierra al instante."""
    r = await _sesion.req("ssap://system.notifications/createAlert", {
        "message": mensaje, "modal": False, "buttons": [{"label": "OK", "focus": True}],
        "onclose": {"uri": "luna://com.webos.settingsservice/setSystemSettings",
                    "params": {"category": categoria, "settings": ajustes}},
        "type": "confirm", "isSysReq": True})
    aid = (r.get("payload") or {}).get("alertId")
    if aid:
        await asyncio.sleep(0.3)
        await _sesion.req("ssap://system.notifications/closeAlert", {"alertId": aid})


async def _ejecutar(accion: str, p: Dict[str, Any]):
    global _last_backlight_ts, _lg_paused
    s = _sesion
    if accion == "apagar":
        await s.req("ssap://system/turnOff")
        print(f"{Color.GREEN}[✓] LG 65\": Apagada correctamente.{Color.END}")
        return True
    if accion == "toast":
        await s.req("ssap://system.notifications/createToast", {"message": p.get("mensaje", "")})
        return True
    if accion == "volumen":
        r = await s.req("ssap://audio/setVolume", {"volume": p.get("volumen", 15)})
        ok = r.get("type") != "error" and (r.get("payload") or {}).get("returnValue", True)
        if ok and _last_lg_info.get("vol_supported", True):
            _last_lg_info["volume"] = p.get("volumen", 15)
            _notificar_estado()
        return bool(ok)
    if accion == "mute":
        r = await s.req("ssap://audio/setMute", {"mute": p.get("mute", True)})
        return r.get("type") != "error"
    if accion == "vol_up":
        try:
            await s.boton("VOLUMEUP")
        except Exception:
            await s.req("ssap://audio/volumeUp")
        return True
    if accion == "vol_down":
        try:
            await s.boton("VOLUMEDOWN")
        except Exception:
            await s.req("ssap://audio/volumeDown")
        return True
    if accion == "ajustes":
        settings = p.get("settings", {})
        await _alerta_con_ajuste(
            p.get("mensaje", "Aplicando configuración..."),
            p.get("category", "picture"),
            settings,
        )
        if "backlight" in settings:
            try:
                _last_lg_info["backlight"] = int(settings["backlight"])
                _last_backlight_ts = time.time()
                _notificar_estado()
            except (TypeError, ValueError):
                _last_backlight_ts = 0.0
        else:
            _last_backlight_ts = 0.0
        return True
    if accion == "solo_audio":
        try:
            r = await s.req("ssap://com.webos.service.tvpower/power/turnOffScreen", timeout=2.0)
            if r.get("type") != "error" and (r.get("payload") or {}).get("returnValue", False):
                return True
        except Exception:
            pass
        await _alerta_con_ajuste(
            "🌙 Pantalla apagada (Solo Audio). Pulsa cualquier tecla para reactivar.",
            "picture",
            {"energySaving": "screen_off"},
        )
        return True
    if accion == "browser":
        r = await s.req("ssap://system.launcher/open", {"target": p.get("url", p.get("target", ""))})
        return (r.get("payload") or {}).get("returnValue", False)
    if accion == "app":
        app_id = p.get("id", "youtube.leanback.v4")
        params = p.get("params", {})
        r = await s.req("ssap://system.launcher/open", {"id": app_id, "params": params})
        ok = (r.get("payload") or {}).get("returnValue", False)
        if not ok and app_id in ("com.telefonica.app.nux", "com.movistar.es"):
            for alt_id in ("movistarplus", "com.telefonica.movistarplus", "com.movistar.es"):
                if alt_id == app_id:
                    continue
                r = await s.req("ssap://system.launcher/open", {"id": alt_id, "params": params})
                if (r.get("payload") or {}).get("returnValue", False):
                    ok = True
                    break
        elif not ok and app_id == "dazn":
            r = await s.req("ssap://system.launcher/open", {"id": "com.dazn.app", "params": params})
            ok = (r.get("payload") or {}).get("returnValue", False)
        elif not ok and app_id == "com.wbd.stream":
            for alt_id in ("com.hbo.hbonow", "com.hbomax.app"):
                r = await s.req("ssap://system.launcher/open", {"id": alt_id, "params": params})
                if (r.get("payload") or {}).get("returnValue", False):
                    ok = True
                    break
        if ok:
            _lg_paused = False
            s._ptr_dirty = True
        return bool(ok)
    if accion == "reset_ptr":
        await s.cerrar_ptr()
        return True
    if accion == "audio_output":
        out = p.get("output", "external_arc")
        r = await s.req("ssap://audio/changeSoundOutput", {"output": out})
        ok = (r.get("payload") or {}).get("returnValue", True)
        if ok:
            _last_lg_info["soundOutput"] = out
            _notificar_estado()
        return bool(ok)
    if accion == "status":
        r = await s.req("ssap://com.webos.applicationManager/getForegroundAppInfo")
        app_id = (r.get("payload") or {}).get("appId", "Desconocida")
        s._foreground_app = app_id
        _last_lg_info["foreground_app"] = app_id
        return app_id
    if accion == "play_pause":
        cmd_uri = "ssap://media.controls/pause" if not _lg_paused else "ssap://media.controls/play"
        btn_name = "PAUSE" if not _lg_paused else "PLAY"
        ok = False
        try:
            r = await s.req(cmd_uri, None, timeout=2.0)
            ok = r.get("type") != "error" and (r.get("payload") or {}).get("returnValue", True)
        except Exception:
            ok = False
        if not ok:
            await s.boton(btn_name)
        _lg_paused = not _lg_paused
        return True
    if accion == "tecla":
        tecla = p.get("tecla", "ENTER").upper()
        if tecla in TECLAS_SSAP:
            uri, pl = TECLAS_SSAP[tecla]
            r = await s.req(uri, pl)
            if tecla == "PLAY":
                _lg_paused = False
            elif tecla == "PAUSE":
                _lg_paused = True
            return r.get("type") != "error"
        await s.boton(tecla)
        return True
    return False


async def _leer_info_actual() -> Dict[str, Any]:
    global _last_backlight_ts
    s = _sesion
    ahora = time.time()

    if not _ws_abierto(s.ws) or not s._sub_vol_ok:
        r_vol = await s.req("ssap://audio/getVolume", timeout=1.5)
        parsed = _parsear_volumen_lg(r_vol.get("payload") or {})
        _last_lg_info.update(parsed)

    if ahora - _last_backlight_ts >= 15.0:
        try:
            r_pic = await s.req(
                "ssap://settings/getSystemSettings",
                {"category": "picture", "keys": ["backlight", "brightness"]},
                timeout=1.5,
            )
            settings = (r_pic.get("payload") or {}).get("settings", {})
            bl = settings.get("backlight", settings.get("brightness", _last_lg_info["backlight"]))
            _last_lg_info["backlight"] = int(bl)
            _last_backlight_ts = time.time()
        except Exception:
            if not _ws_abierto(s.ws):
                raise

    return dict(_last_lg_info)


def obtener_info_lg() -> Dict[str, Any]:
    """Obtiene volumen, salida de audio y brillo de LG usando suscripción SSAP en caché."""
    if _ws_abierto(_sesion.ws) and _sesion._sub_vol_ok and (time.time() - _last_backlight_ts < 15.0):
        return dict(_last_lg_info)
    try:
        fut = asyncio.run_coroutine_threadsafe(_con_reintento(_leer_info_actual), _loop())
        return fut.result(timeout=3.0)
    except Exception:
        return dict(_last_lg_info)


def obtener_foreground_app_lg() -> str:
    """Devuelve la app en primer plano cacheada o consultada vía SSAP."""
    if _ws_abierto(_sesion.ws) and _sesion._sub_app_ok and _sesion._foreground_app:
        return _sesion._foreground_app
    res = run_lg("status")
    return res if isinstance(res, str) else ""


async def enviar_comando_lg(accion: str, payload_extra: Optional[Dict[str, Any]] = None) -> bool:
    """Envía una acción a la LG reutilizando la conexión persistente."""
    try:
        import websockets  # noqa: F401
    except ImportError:
        print(f"{Color.RED}[!] Librería 'websockets' no disponible.{Color.END}")
        return False
    p = payload_extra or {}
    fut = asyncio.run_coroutine_threadsafe(_con_reintento(lambda: _ejecutar(accion, p)), _loop())
    try:
        return bool(await asyncio.wrap_future(fut))
    except Exception as e:
        print(f"{Color.YELLOW}[!] LG 65\" ({discovery.resolver_ip_lg()}): {accion} falló: {type(e).__name__} {e}{Color.END}")
        return False


def precalentar() -> None:
    """Abre la conexión con la LG al arrancar el servidor para que la primera pulsación sea instantánea."""
    if estado_lg() != "on":
        return
    fut = asyncio.run_coroutine_threadsafe(_con_reintento(lambda: _ejecutar("status", {})), _loop())
    fut.add_done_callback(_silenciar_futuro)


def programar_temporizador_lg(minutos: float = 90.0):
    """Programa el temporizador interno persistido para apagar la LG."""
    timers.programar_timer("lg", minutos, apagar_lg)


def cancelar_temporizador_lg(silencioso: bool = False):
    had = timers.cancelar_timer("lg")
    if not silencioso:
        if had:
            if estado_lg() == "on":
                run_lg("toast", {"mensaje": "⏱️ Temporizador de apagado LG: CANCELADO"})
            print(f"{Color.GREEN}[✓] LG 65\": Temporizador de apagado cancelado.{Color.END}")
        else:
            print(f"{Color.CYAN}[*] LG 65\": No había temporizadores activos.{Color.END}")


def apagar_lg():
    print(f"{Color.CYAN}[*] Apagando LG 65\" ({discovery.resolver_ip_lg()})...{Color.END}")
    cancelar_temporizador_lg(silencioso=True)
    run_lg("apagar")


def lg_noche(minutos: float = 90.0):
    print(f"\n{Color.BOLD}🌙 [LG 65\"] ACTIVANDO MODO NOCHE...{Color.END}")
    print(f"  • Retroiluminación: {Color.CYAN}6%{Color.END}")
    con_timer = minutos and minutos > 0
    if con_timer:
        print(f"  • Temporizador de apagado: {Color.CYAN}{minutos} minutos ({minutos/60:.1f}h){Color.END}")
        msg_ajuste = f"🌙 Modo Noche: Retroiluminación al 6% | Temporizador {int(minutos)}m"
        msg_toast = f"🌙 Modo Noche LG: Retroiluminación 6% | Apagado automático en {int(minutos)}m"
    else:
        print(f"  • Temporizador de apagado: {Color.CYAN}Desactivado{Color.END}")
        msg_ajuste = "🌙 Modo Noche: Retroiluminación al 6% | Sin temporizador"
        msg_toast = "🌙 Modo Noche LG: Retroiluminación 6% (sin temporizador)"

    run_lg("ajustes", {
        "category": "picture",
        "settings": {
            "backlight": "6",
            "brightness": "45",
            "energySaving": "min",
        },
        "mensaje": msg_ajuste,
    })
    run_lg("toast", {"mensaje": msg_toast})
    if con_timer:
        programar_temporizador_lg(minutos)
        print(f"{Color.GREEN}[✓] LG 65\": Retroiluminación reducida al 6% y temporizador de {int(minutos)}m activado.{Color.END}\n")
    else:
        cancelar_temporizador_lg(silencioso=True)
        print(f"{Color.GREEN}[✓] LG 65\": Retroiluminación reducida al 6% (sin temporizador).{Color.END}\n")


def lg_dia():
    print(f"\n{Color.BOLD}☀️ [LG 65\"] ACTIVANDO MODO DÍA...{Color.END}")
    run_lg("ajustes", {
        "category": "picture",
        "settings": {
            "backlight": "100",
            "brightness": "55",
            "contrast": "95",
            "energySaving": "off",
        },
        "mensaje": "☀️ Modo Día: Brillo máximo (100%)",
    })
    run_lg("toast", {"mensaje": "☀️ Modo Día LG: Brillo al 100% para máxima claridad"})
    print(f"{Color.GREEN}[✓] LG 65\": Brillo al 100%, contraste 95% y ahorro de energía desactivado.{Color.END}\n")


def lg_cine():
    print(f"\n{Color.BOLD}🎬 [LG 65\"] ACTIVANDO MODO CINE (FILMMAKER MODE D65)...{Color.END}")
    run_lg("ajustes", {
        "category": "picture",
        "settings": {
            "pictureMode": "filmMaker",
            "energySaving": "off",
            "truMotion": "off",
        },
        "mensaje": "🎬 Modo Cine: Filmmaker Mode D65 activo",
    })
    run_lg("toast", {"mensaje": "🎬 Modo Cine LG: Filmmaker Mode ON | 24fps puras | TruMotion OFF"})
    print(f"{Color.GREEN}[✓] LG 65\": Filmmaker Mode activo (colores D65 de director, sin suavizado artificial).{Color.END}\n")


def lg_juego():
    print(f"\n{Color.BOLD}🎮 [LG 65\"] ACTIVANDO MODO JUEGO (LATENCIA MÍNIMA ~9ms)...{Color.END}")
    run_lg("ajustes", {
        "category": "picture",
        "settings": {
            "pictureMode": "game",
            "energySaving": "off",
            "truMotion": "off",
            "gameMode": "on",
            "hdrGameHGiG": "on",
        },
        "mensaje": "🎮 Modo Juego: Game Optimizer ON | ALLM ON | HGiG ON",
    })
    run_lg("toast", {"mensaje": "🎮 Modo Juego LG: Input Lag ~9ms | ALLM ON | HGiG ON"})
    print(f"{Color.GREEN}[✓] LG 65\": Game Optimizer ON (~9ms lag, ALLM para consolas/PC, HGiG calibrado).{Color.END}\n")


def lg_descanso():
    print(f"\n{Color.BOLD}👁️ [LG 65\"] ACTIVANDO MODO DESCANSO VISUAL (CONFORT OCULAR)...{Color.END}")
    run_lg("ajustes", {
        "category": "picture",
        "settings": {
            "backlight": "30",
            "brightness": "48",
            "colorTemperature": "warm50",
            "energySaving": "med",
        },
        "mensaje": "👁️ Confort Ocular: Temperatura Cálida (Warm 50) | Filtro Azul",
    })
    run_lg("toast", {"mensaje": "👁️ Confort Ocular LG: Filtro de luz azul activado (Warm 50)"})
    print(f"{Color.GREEN}[✓] LG 65\": Modo Descanso Visual activado (filtra luz azul y relaja la vista).{Color.END}\n")


def lg_solo_audio():
    print(f"\n{Color.BOLD}📻 [LG 65\"] ACTIVANDO MODO SOLO AUDIO...{Color.END}")
    run_lg("solo_audio")


def lg_volumen(nivel: int):
    nivel = max(0, min(100, nivel))
    run_lg("volumen", {"volumen": nivel})


def lg_mute(mute: Optional[bool] = None):
    if mute is None:
        run_lg("tecla", {"tecla": "MUTE"})
    else:
        run_lg("mute", {"mute": mute})
