"""Pruebas unitarias para mando-tv (Xiaomi, LG, Discovery, Streaming, Timers, Acestream y Server)."""
import asyncio
import io
import json
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mando_tv import acestream, config, discovery, guest_tunnel, lg, metrics, server, siri_nl, streaming, timers, xiaomi


class TestEscenas(unittest.TestCase):
    def test_ir_salon_apaga_xiaomi_y_enciende_lg(self):
        from mando_tv import scenes
        with patch.object(scenes, "apagar_xiaomi") as off, patch.object(scenes, "encender_lg", return_value=True) as on:
            msg = scenes.ir_salon()
        off.assert_called_once(); on.assert_called_once()
        self.assertFalse(msg.startswith("ERROR"))

    def test_ir_cuarto_avisa_si_la_xiaomi_no_responde(self):
        from mando_tv import scenes
        with patch.object(scenes, "apagar_lg") as off, patch.object(scenes, "encender_xiaomi", return_value=False):
            msg = scenes.ir_cuarto()
        off.assert_called_once()
        self.assertTrue(msg.startswith("ERROR"))
        self.assertIn("mando físico", msg)
        self.assertLessEqual(len(msg), 50)


class TestXiaomiControl(unittest.TestCase):
    def setUp(self):
        resolver = patch.object(discovery, "resolver_ip_xiaomi", return_value="192.0.2.2")
        resolver.start()
        self.addCleanup(resolver.stop)
        xiaomi.invalidar_cache_xiaomi()
        xiaomi._adb_conectado = True
        xiaomi._adb_saneado = False
        xiaomi._wol_ts = 0.0
        xiaomi._last_interactive_ts = 0.0
        xiaomi._vol_min = 0
        xiaomi._vol_max = 100

    def test_cola_mide_descartes_fuera_de_latencia(self):
        cola = xiaomi._XiaomiDispatcher()
        metrics.reset_metrics()
        self.addCleanup(metrics.reset_metrics)
        with patch.object(cola, "_ensure_worker"):
            for key in "abcdef":
                self.assertTrue(cola.enqueue_key(key, bool))
            self.assertFalse(cola.enqueue_key("a", bool))
            self.assertTrue(cola.enqueue_key("g", bool))
        devices = metrics.get_health_snapshot()["devices"]
        self.assertEqual(devices["xiaomi"]["total"], 0)
        self.assertEqual(devices["http"]["total"], 0)
        self.assertEqual(devices["xiaomi_drops"]["err"], 2)

    def test_tecla_no_cuenta_desconexion_como_exito(self):
        with patch.object(xiaomi._dispatcher, "enqueue_key") as enqueue:
            xiaomi.despachar_tecla("up", "input keyevent 19")
            pulsar = enqueue.call_args.args[1]
            for result, ok in [(None, False), (MagicMock(returncode=1), False), (MagicMock(returncode=0), True)]:
                with patch.object(xiaomi, "ejecutar_adb_xiaomi", return_value=result):
                    self.assertIs(pulsar(), ok)

    def test_keyevent_simple_va_por_monkey_sin_shell(self):
        with patch.object(xiaomi._monkey, "press", return_value=True) as press, \
             patch.object(xiaomi, "_ejecutar_adb_raw") as raw:
            res = xiaomi.ejecutar_adb_xiaomi("input keyevent 19")
        press.assert_called_once_with(xiaomi.discovery.resolver_ip_xiaomi(), "19")
        raw.assert_not_called()
        self.assertEqual(res.returncode, 0)

    def test_keyevent_cae_a_input_si_monkey_falla_y_compuestos_no_usan_monkey(self):
        ok = MagicMock(returncode=0, stdout="", stderr="")
        with patch.object(xiaomi._monkey, "press", return_value=False) as press, \
             patch.object(xiaomi, "_ejecutar_adb_raw", return_value=ok) as raw:
            xiaomi.ejecutar_adb_xiaomi("input keyevent 19")
            xiaomi.ejecutar_adb_xiaomi("input keyevent 176 || input keyevent 82")
        press.assert_called_once()
        self.assertEqual([c[0][1] for c in raw.call_args_list],
                         ["input keyevent 19", "input keyevent 176 || input keyevent 82"])

    def test_monkey_sin_conexion_lo_arranca_una_vez_por_ventana(self):
        mk = xiaomi._MonkeyKeys()
        with patch.object(xiaomi.subprocess, "run", side_effect=OSError("sin adb")), \
             patch.object(xiaomi._adb_shell, "exec") as ex:
            self.assertFalse(mk.press("10.0.0.9", "19"))
            self.assertFalse(mk.press("10.0.0.9", "19"))
        ex.assert_called_once()
        self.assertIn("pidof com.android.commands.monkey", ex.call_args[0][1])
        self.assertIn("monkey --port 1080", ex.call_args[0][1])

    def test_apagar_xiaomi_restores_backlight_and_uses_keycode_sleep(self):
        with patch.object(xiaomi, "cancelar_temporizador_xiaomi"), \
             patch.object(xiaomi, "ejecutar_adb_xiaomi") as mock_adb:
            xiaomi.apagar_xiaomi()
        mock_adb.assert_called_once()
        cmd = mock_adb.call_args[0][0]
        self.assertIn("stay_on_while_plugged_in 0", cmd)
        self.assertIn("input keyevent 223", cmd)
        self.assertIn("dispatch pause", cmd)
        self.assertNotIn("stay_on_while_plugged_in 7", cmd)
        self.assertNotIn("picture_backlight 0", cmd)
        self.assertNotIn("screen_brightness 0", cmd)
        self.assertNotIn("keyevent 164", cmd)

    def test_encender_xiaomi_uses_wakeup_and_heals_zero_backlight(self):
        with patch.object(discovery, "resolver_ip_xiaomi", return_value="192.168.1.172"), \
             patch.object(discovery, "puerto_abierto", return_value=True), \
             patch.object(xiaomi, "enviar_wol"), \
             patch.object(xiaomi, "conectar_adb_xiaomi", return_value=True), \
             patch.object(xiaomi, "ejecutar_adb_xiaomi") as mock_adb:
            ok = xiaomi.encender_xiaomi()
        self.assertTrue(ok)
        cmd = mock_adb.call_args[0][0]
        self.assertIn("stay_on_while_plugged_in 0", cmd)
        self.assertIn("input keyevent 224", cmd)
        self.assertIn("picture_backlight 50", cmd)
        self.assertIn("screen_brightness 128", cmd)

    def test_parse_media_session_volume_conserva_mute_cacheado(self):
        xiaomi._info_cache["muted"] = True
        p = xiaomi._parsear_estado_xiaomi(
            "mWakefulness=Awake\nDisplay Power: state=ON\n---AUDIO---\n"
            "[v] Stream: STREAM_MUSIC  (3)\n[v] volume is 9 in range [0..15]\n---PIC---\nP:50\nB:128\n"
        )
        self.assertEqual((p["volume_raw"], p["volume_max"], p["volume"]), (9, 15, 60))
        self.assertTrue(p["muted"])

    def test_parse_sin_audio_conserva_volumen_cacheado(self):
        xiaomi._info_cache.update(volume=40, volume_raw=6)
        p = xiaomi._parsear_estado_xiaomi("mWakefulness=Awake\nDisplay Power: state=ON\n---AUDIO---\n---PIC---\nP:50\n")
        self.assertEqual((p["volume"], p["volume_raw"]), (40, 6))

    def test_sondeo_solo_usa_dumpsys_audio_cada_minuto(self):
        xiaomi._audio_full_ts = 0.0
        ok = MagicMock(returncode=0, stdout="mWakefulness=Awake\n[v] volume is 3 in range [0..15]\nP:50\n")
        with patch.object(xiaomi.discovery, "puerto_abierto", return_value=True), \
             patch.object(xiaomi, "sanear_ajustes_xiaomi_si_necesario"), \
             patch.object(xiaomi, "ejecutar_adb_xiaomi", return_value=ok) as mock_adb:
            xiaomi.estado_y_info_xiaomi()
            xiaomi.invalidar_cache_xiaomi()
            xiaomi.estado_y_info_xiaomi()
        primera, segunda = (c[0][0] for c in mock_adb.call_args_list)
        self.assertIn("dumpsys audio", primera)
        self.assertNotIn("dumpsys audio", segunda)
        self.assertIn("media_session volume --stream 3 --get", segunda)

    def test_parse_dumpsys_audio_max100_max15_muted_and_dreaming_states(self):
        sample_100 = (
            "mWakefulness=Dreaming\n"
            "Display Power: state=ON\n"
            "---AUDIO---\n"
            "- STREAM_MUSIC:\n"
            "   Muted: false\n"
            "   Muted Internally: false\n"
            "   Min: 0\n"
            "   Max: 100\n"
            "   streamVolume:12\n"
            "   Devices: speaker\n"
            "---PIC---\n"
            "P:80\nB:200\n"
        )
        p100 = xiaomi._parsear_estado_xiaomi(sample_100)
        self.assertTrue(p100["is_on"])
        self.assertEqual(p100["volume"], 12)
        self.assertEqual(p100["volume_max"], 100)
        self.assertFalse(p100["muted"])
        self.assertEqual(p100["backlight"], 80)

        sample_15_muted = (
            "mWakefulness=Awake\n"
            "Display Power: state=ON\n"
            "---AUDIO---\n"
            "- STREAM_MUSIC:\n"
            "   Muted: true\n"
            "   Min: 0\n"
            "   Max: 15\n"
            "   streamVolume:8\n"
            "   Devices: hdmi\n"
            "---PIC---\n"
            "P:50\n"
        )
        p15 = xiaomi._parsear_estado_xiaomi(sample_15_muted)
        self.assertTrue(p15["is_on"])
        self.assertEqual(p15["volume"], 53)
        self.assertEqual(p15["volume_max"], 15)
        self.assertTrue(p15["muted"])
        self.assertEqual(p15["audio_device"], "hdmi")

        sample_asleep = "mWakefulness=Asleep\nDisplay Power: state=OFF\nP:50\n"
        p_off = xiaomi._parsear_estado_xiaomi(sample_asleep)
        self.assertFalse(p_off["is_on"])

    def test_xiaomi_volumen_dynamic_scaling_100_and_15(self):
        xiaomi._vol_min = 0
        xiaomi._vol_max = 100
        with patch.object(xiaomi, "ejecutar_adb_xiaomi", return_value=MagicMock(returncode=0)) as mock_adb:
            xiaomi.xiaomi_volumen(50, escala_porcentaje=True)
        self.assertIn("--set 50", mock_adb.call_args[0][0])

        xiaomi._vol_max = 15
        with patch.object(xiaomi, "ejecutar_adb_xiaomi", return_value=MagicMock(returncode=0)) as mock_adb:
            xiaomi.xiaomi_volumen(50, escala_porcentaje=True)
        self.assertIn("--set 8", mock_adb.call_args[0][0])

    def test_estado_xiaomi_asleep_or_zero_backlight_reports_standby(self):
        fake_res = MagicMock(returncode=0, stdout="mWakefulness=Asleep\nP:50\nB:128\nV:5\n")
        xiaomi._adb_saneado = True
        with patch.object(discovery, "resolver_ip_xiaomi", return_value="192.168.1.172"), \
             patch.object(discovery, "puerto_abierto", return_value=True), \
             patch.object(xiaomi, "ejecutar_adb_xiaomi", return_value=fake_res):
            info = xiaomi.estado_y_info_xiaomi()
        self.assertEqual(info["state"], "standby")
        self.assertFalse(info["online"])

        xiaomi.invalidar_cache_xiaomi()
        fake_awake_zero = MagicMock(returncode=0, stdout="mWakefulness=Awake\nP:0\nB:0\nV:5\n")
        with patch.object(discovery, "resolver_ip_xiaomi", return_value="192.168.1.172"), \
             patch.object(discovery, "puerto_abierto", return_value=True), \
             patch.object(xiaomi, "ejecutar_adb_xiaomi", return_value=fake_awake_zero):
            info2 = xiaomi.estado_y_info_xiaomi()
        self.assertEqual(info2["state"], "standby")


class TestLgControl(unittest.TestCase):
    def setUp(self):
        lg._lg_paused = False
        lg._anti_tdt_last_ts = 0.0

    def test_parsear_volumen_lg_tv_speaker_and_arc_minus_one(self):
        ok_payload = {
            "volumeStatus": {
                "volume": 14,
                "maxVolume": 100,
                "muteStatus": True,
                "adjustVolume": True,
                "soundOutput": "tv_speaker",
            }
        }
        parsed = lg._parsear_volumen_lg(ok_payload)
        self.assertEqual(parsed["volume"], 14)
        self.assertEqual(parsed["vol_max"], 100)
        self.assertTrue(parsed["vol_supported"])
        self.assertTrue(parsed["muted"])
        self.assertEqual(parsed["soundOutput"], "tv_speaker")

        arc_payload = {
            "volumeStatus": {
                "volume": -1,
                "maxVolume": 100,
                "muteStatus": False,
                "adjustVolume": False,
                "soundOutput": "external_arc",
            }
        }
        parsed_arc = lg._parsear_volumen_lg(arc_payload)
        self.assertIsNone(parsed_arc["volume"])
        self.assertFalse(parsed_arc["vol_supported"])
        self.assertEqual(parsed_arc["soundOutput"], "external_arc")

    def test_guardar_client_key_persists_atomically(self):
        with tempfile.TemporaryDirectory() as tmp:
            cfg_file = Path(tmp) / "lg.json"
            cfg_file.write_text(json.dumps({"ip": "192.168.1.171", "client_key": ""}), encoding="utf-8")
            with patch.object(lg, "LG_CONFIG_PATH", str(cfg_file)):
                lg._guardar_client_key("192.168.1.251", "abc-secret-key")
            saved = json.loads(cfg_file.read_text(encoding="utf-8"))
            self.assertEqual(saved["ip"], "192.168.1.251")
            self.assertEqual(saved["client_key"], "abc-secret-key")

    def test_redirigir_si_tdt_deduplicates_within_cooldown(self):
        with patch.object(discovery, "resolver_ip_lg", return_value="192.168.1.251"), \
             patch.object(lg, "puerto_abierto", return_value=True), \
             patch("time.sleep"), \
             patch.object(lg, "run_lg", side_effect=["com.webos.app.livetv", True]) as mock_run:
            first = lg.redirigir_si_tdt()
            second = lg.redirigir_si_tdt()
        self.assertTrue(first)
        self.assertTrue(second)
        self.assertEqual(mock_run.call_count, 2)

    def test_lg_play_pause_toggles_between_pause_and_play(self):
        calls = []

        async def fake_req(uri, payload=None, timeout=3.0):
            calls.append(uri)
            return {"type": "response", "payload": {"returnValue": True}}

        async def run_both():
            with patch.object(lg._sesion, "req", side_effect=fake_req):
                await lg._ejecutar("play_pause", {})
                await lg._ejecutar("play_pause", {})

        loop = asyncio.new_event_loop()
        try:
            loop.run_until_complete(run_both())
        finally:
            loop.close()

        self.assertEqual(calls, ["ssap://media.controls/pause", "ssap://media.controls/play"])


class TestTimersScheduler(unittest.TestCase):
    def test_internal_timer_programar_restante_cancelar_and_restaurar(self):
        with tempfile.TemporaryDirectory() as tmp:
            json_path = str(Path(tmp) / "timer_xiaomi.json")
            legacy_path = str(Path(tmp) / "legacy_xm.meta")
            fired = []
            with patch.dict(timers.TIMER_JSON_FILES, {"xiaomi": json_path}), \
                 patch.dict(timers._LEGACY_FILES, {"xiaomi": legacy_path}):
                timers.cancelar_timer("xiaomi")
                secs = timers.programar_timer("xiaomi", 10.0, lambda: fired.append(True))
                self.assertEqual(secs, 600)
                rem = timers.obtener_tiempo_restante_timer("xiaomi")
                self.assertGreater(rem, 595)
                self.assertLessEqual(rem, 600)
                self.assertTrue(Path(json_path).exists())

                # Simular reinicio limpiando solo memoria y restaurando desde disco
                with timers._lock:
                    prev = timers._active_timers.pop("xiaomi", None)
                    if prev:
                        prev.cancel()
                    timers._active_meta.clear()
                timers.restaurar_timers({"xiaomi": lambda: fired.append("restored")})
                self.assertGreater(timers.obtener_tiempo_restante_timer("xiaomi"), 590)

                had = timers.cancelar_timer("xiaomi")
                self.assertTrue(had)
                self.assertEqual(timers.obtener_tiempo_restante_timer("xiaomi"), 0)
                self.assertFalse(Path(json_path).exists())


class TestDiscoveryStreamingAndAcestream(unittest.TestCase):
    def test_dhcp_lg_prefiere_mac_a_puerto_antiguo_abierto(self):
        estado = dict(discovery._estado["lg"], ip="192.0.2.1", ts_ok=0, ts_fail=0)
        with patch.dict(discovery._estado, lg=estado), patch.object(config, "MAC_LG", "aa:bb:cc:dd:ee:ff"), patch.object(
            config, "IP_LG", estado["ip"]
        ), patch.object(discovery, "puerto_abierto", return_value=True), patch.object(
            discovery, "obtener_ips_arp_por_mac", return_value=["192.0.2.2"]
        ) as arp, patch.object(discovery, "_guardar_ip_json") as guardar:
            for _ in range(2):
                self.assertEqual(discovery.resolver_ip_lg(), "192.0.2.2")
            guardar.assert_called_once()
            arp.assert_called_once()

    def test_elegir_ip_por_mac_filters_foreign_devices(self):
        with patch.object(discovery, "obtener_ips_arp_por_mac", return_value=["192.168.1.172"]):
            chosen = discovery._elegir_ip_por_mac(["192.168.1.50", "192.168.1.172"], "AA:BB:CC:DD:EE:02")
        self.assertEqual(chosen, "192.168.1.172")

        with patch.object(discovery, "obtener_ips_arp_por_mac", return_value=["192.168.1.172"]):
            none_chosen = discovery._elegir_ip_por_mac(["192.168.1.50"], "AA:BB:CC:DD:EE:02")
        self.assertIsNone(none_chosen)

        with patch.object(discovery, "obtener_ips_arp_por_mac", return_value=[]):
            self.assertIsNone(discovery._elegir_ip_por_mac(["192.168.1.50"], "AA:BB:CC:DD:EE:02"))

    def test_streaming_does_not_hijack_youtube_searches(self):
        es_tv, dial, plat, _ = streaming.resolver_canal_o_plataforma("discovery", "youtube")
        self.assertFalse(es_tv)
        self.assertIsNone(dial)
        self.assertEqual(plat, "youtube")

        es_tv2, dial2, plat2, _ = streaming.resolver_canal_o_plataforma("Antena 3", "movistar")
        self.assertTrue(es_tv2)
        self.assertEqual(dial2, "3")
        self.assertEqual(plat2, "movistar")

        es_tv3, dial3, plat3, _ = streaming.resolver_canal_o_plataforma("canal gol", "smarttube")
        self.assertTrue(es_tv3)
        self.assertEqual(dial3, "68")
        self.assertEqual(plat3, "movistar")

    def test_cmd_lanzar_xiaomi_uses_deeplink_search_and_package(self):
        cmd = streaming._cmd_lanzar_xiaomi("smarttube", "lofi chill")
        self.assertIn("android.intent.action.VIEW", cmd)
        self.assertIn("search_query=lofi+chill", cmd)
        self.assertIn("-p org.smarttube.stable", cmd)

    def test_streaming_max_hbo_deeplink(self):
        cmd = streaming._cmd_lanzar_xiaomi("max", "the last of us")
        self.assertIn("com.wbd.stream", cmd)
        self.assertIn("play.max.com/search", cmd)

    @patch.object(acestream, "_mac_ip", lambda: "192.0.2.3")
    def test_acestream_restarts_proxy_when_hash_changes(self):
        acestream._current_ace_hash = "a" * 40
        new_hash = "b" * 40
        with tempfile.TemporaryDirectory() as tmp:
            hls_dir = Path(tmp)
            (hls_dir / "stream.m3u8").write_text("#EXTM3U\n", encoding="utf-8")
            fake_proc = MagicMock()
            fake_proc.poll.return_value = None
            with patch.object(acestream, "HLS_DIR", hls_dir), \
                 patch.object(acestream, "engine_running", return_value=True), \
                 patch.object(acestream, "proxy_running", return_value=True), \
                 patch.object(acestream, "proxy_start", return_value=True) as mock_proxy_start, \
                 patch("subprocess.Popen", return_value=fake_proc), \
                 patch("subprocess.run"), \
                 patch("time.sleep"):
                url = acestream.hls_start(new_hash)
            mock_proxy_start.assert_called_once_with(new_hash)
            self.assertIsNotNone(url)


class TestServerResilience(unittest.TestCase):
    def _call_do_get_raw(self, path: str) -> str:
        handler = server.MandoHandler.__new__(server.MandoHandler)
        handler.path = path
        handler.headers = {"Host": "localhost:8899"}
        out = io.BytesIO()
        handler.wfile = out
        handler.send_response = MagicMock()
        handler.send_header = MagicMock()
        handler.end_headers = MagicMock()
        handler.do_GET()
        return out.getvalue().decode("utf-8")

    def _call_do_get(self, path: str):
        return json.loads(self._call_do_get_raw(path))

    def _call_do_post(self, path: str, body_dict: dict):
        body = json.dumps(body_dict).encode("utf-8")
        handler = server.MandoHandler.__new__(server.MandoHandler)
        handler.path = path
        handler.headers = {
            "Host": "localhost:8899",
            "Content-Type": "application/json",
            "Content-Length": str(len(body)),
        }
        handler.rfile = io.BytesIO(body)
        out = io.BytesIO()
        handler.wfile = out
        handler.send_response = MagicMock()
        handler.send_header = MagicMock()
        handler.end_headers = MagicMock()
        handler.do_POST()
        return json.loads(out.getvalue().decode("utf-8"))

    def test_protocol_version_is_http_1_1(self):
        self.assertEqual(server.MandoHandler.protocol_version, "HTTP/1.1")

    @patch.object(server, "_ip_local", lambda: "192.0.2.3")
    def test_api_health_returns_metrics_without_network(self):
        metrics.reset_metrics()
        metrics.record_op("lg", "tecla", 0.5, 14.0, True)
        data = self._call_do_get("/api/health")
        self.assertTrue(data["ok"])
        self.assertIn("uptime_s", data)
        self.assertEqual(data["devices"]["lg"]["ok"], 1)
        self.assertEqual(data["devices"]["lg"]["p50_ms"], 14.0)

    def test_api_status_handles_worker_timeout_without_crashing(self):
        server._cache_status = b""
        server._cache_status_ts = 0.0
        bad_fut = MagicMock()
        bad_fut.result.side_effect = TimeoutError("slow tv")
        with patch.object(server._status_pool, "submit", return_value=bad_fut), \
             patch.object(discovery, "resolver_ip_lg", return_value="192.168.1.171"), \
             patch.object(discovery, "resolver_ip_xiaomi", return_value="192.168.1.172"), \
             patch.object(server, "_ip_local", return_value="192.168.1.158"):
            data = self._call_do_get("/api/status")
        self.assertEqual(data["lg_state"], "standby")
        self.assertEqual(data["xiaomi_state"], "standby")
        self.assertEqual(data["server_ip"], "192.168.1.158")

    def test_api_action_post_and_rejects_lg_only_commands_on_xiaomi(self):
        with patch.object(server.MandoHandler, "ejecutar_comando"):
            res = self._call_do_post("/api/action", {"cmd": "up", "target": "lg", "val": "0"})
        self.assertTrue(res["ok"])
        self.assertIn("Arriba", res["mensaje"])

        data = self._call_do_post("/api/action?cmd=solo_audio&target=xiaomi", {})
        self.assertFalse(data["ok"])
        self.assertIn("LG", data["mensaje"])

    def test_api_action_noche_uses_custom_timer_label(self):
        with patch.object(server.MandoHandler, "ejecutar_comando"):
            d45 = self._call_do_post("/api/action?cmd=noche&target=lg&val=45", {})
            d0 = self._call_do_post("/api/action?cmd=noche&target=lg&val=0", {})
        self.assertTrue(d45["ok"])
        self.assertIn("45m", d45["mensaje"])
        self.assertTrue(d0["ok"])
        self.assertIn("Sin temp.", d0["mensaje"])

    def test_estado_xiaomi_transient_adb_error_preserves_on_state(self):
        xiaomi._info_cache = {
            "state": "on",
            "online": True,
            "volume": 40,
            "volume_raw": 40,
            "volume_max": 100,
            "muted": False,
            "audio_device": "speaker",
            "backlight": 60,
        }
        xiaomi._info_cache_ts = 0.0
        xiaomi._adb_saneado = True
        with patch.object(discovery, "resolver_ip_xiaomi", return_value="192.168.1.172"), \
             patch.object(discovery, "puerto_abierto", return_value=True), \
             patch.object(xiaomi, "ejecutar_adb_xiaomi", return_value=None), \
             patch.object(xiaomi, "conectar_adb_xiaomi", return_value=False):
            info = xiaomi.estado_y_info_xiaomi()
        self.assertEqual(info["state"], "on")
        self.assertTrue(info["online"])

    def test_api_status_includes_lg_app(self):
        server._cache_status = b""
        server._cache_status_ts = 0.0
        with patch.object(server, "_consultar_estado_lg", return_value={
            "lg_online": True, "lg_state": "on", "lg_ip": "192.168.1.251",
            "lg_vol": 10, "lg_vol_max": 100, "lg_vol_supported": True,
            "lg_muted": False, "lg_backlight": 100, "lg_audio": "tv_speaker",
            "lg_app": "com.telefonica.app.nux",
        }), patch.object(server, "_consultar_estado_xiaomi", return_value={
            "xiaomi_online": False, "xiaomi_state": "standby", "xiaomi_ip": "192.168.1.209",
            "xiaomi_vol": 0, "xiaomi_vol_max": 100, "xiaomi_muted": False,
            "xiaomi_audio_device": "speaker", "xiaomi_backlight": 0,
        }), patch.object(server, "_ip_local", return_value="192.168.1.158"):
            data = self._call_do_get("/api/status?fresh=1")
        self.assertEqual(data["lg_app"], "com.telefonica.app.nux")

    def test_web_pages_zero_cdn_and_studio_ui(self):
        index_html = self._call_do_get_raw("/")
        self.assertNotIn("cdn.tailwindcss.com", index_html)
        self.assertIn("Mando", index_html)
        for token in (
            "volFader", "sheetApps", "sheetPicture", "sheetAce", "sheetMore", "/api/events",
            "black-translucent", "sheet-drag-header", "sheet-body",
            "iniciarGestosHojas", "toggleGuestTunnel", "manifest.webmanifest",
        ):
            self.assertIn(token, index_html)
        # Sin aspa: las hojas se cierran con el dock (alterna) o tocando el fondo
        self.assertNotIn("sheet-close", index_html)
        self.assertIn("_activeSheet === id && !anchor", index_html)
        self.assertIn("if(event.target===this)cerrarHoja()", index_html)

        siri_html = self._call_do_get_raw("/siri")
        self.assertNotIn("cdn.tailwindcss.com", siri_html)
        self.assertIn("Siri", siri_html)
        self.assertIn("shortcutsList", siri_html)
        self.assertIn("/api/siri/nl", siri_html)

    def test_pwa_assets_routes(self):
        manifest = self._call_do_get("/manifest.webmanifest")
        self.assertEqual(manifest["display"], "standalone")
        self.assertEqual(manifest["short_name"], "Mando TV")

        for asset_path, expected_prefix in (
            ("/apple-touch-icon.png", b"\x89PNG\r\n\x1a\n"),
            ("/icon.svg", b"<svg"),
        ):
            h = server.MandoHandler.__new__(server.MandoHandler)
            h.path = asset_path
            h.headers = {"Host": "localhost:8899"}
            out = io.BytesIO()
            h.wfile = out
            h.send_response = MagicMock()
            h.send_header = MagicMock()
            h.end_headers = MagicMock()
            h.do_GET()
            h.send_response.assert_called_with(200)
            self.assertTrue(out.getvalue().startswith(expected_prefix))


class TestGuestTunnelAndSecurity(unittest.TestCase):
    def tearDown(self):
        guest_tunnel.stop_tunnel()

    def _raw_request(self, method: str, path: str, headers: dict, body: bytes = b""):
        h = server.MandoHandler.__new__(server.MandoHandler)
        h.path = path
        h.headers = headers
        h.rfile = io.BytesIO(body)
        out = io.BytesIO()
        h.wfile = out
        h.send_response = MagicMock()
        h.send_header = MagicMock()
        h.end_headers = MagicMock()
        if method == "POST":
            h.do_POST()
        else:
            h.do_GET()
        sent_headers = [call.args for call in h.send_header.call_args_list]
        status = h.send_response.call_args[0][0] if h.send_response.called else None
        return status, sent_headers, out.getvalue()

    def test_guest_tunnel_start_validate_expiry_and_stop(self):
        fake_proc = MagicMock()
        fake_proc.poll.return_value = None
        fake_proc.stdout = iter([
            "2026-12-10T12:00:00Z INF +-----------------------------------+\n",
            "2026-12-10T12:00:00Z INF |  https://demo-guest-test.trycloudflare.com  |\n",
        ])
        with patch.object(guest_tunnel, "_find_cloudflared", return_value="/opt/homebrew/bin/cloudflared"), \
             patch("subprocess.Popen", return_value=fake_proc):
            res = guest_tunnel.start_tunnel(8899, ttl_s=60)

        self.assertTrue(res["ok"])
        self.assertTrue(res["active"])
        self.assertTrue(res["url"].startswith("https://demo-guest-test.trycloudflare.com/?guest="))
        tok = res["url"].split("?guest=", 1)[1]
        self.assertTrue(guest_tunnel.validate_token(tok))
        self.assertFalse(guest_tunnel.validate_token("token-invalido"))

        with guest_tunnel._lock:
            guest_tunnel._expires_at = time.time() - 1.0
        self.assertFalse(guest_tunnel.validate_token(tok))
        self.assertFalse(guest_tunnel.get_status()["active"])

        stopped = guest_tunnel.stop_tunnel()
        self.assertTrue(stopped["ok"])
        self.assertFalse(stopped["active"])

    @patch.object(server, "_ip_local", lambda: "192.0.2.3")
    def test_external_access_requires_valid_guest_token_and_blocks_admin_routes(self):
        with patch.dict("os.environ", {"MANDO_PUBLIC_URL": "https://demo-mando.trycloudflare.com"}):
            res = guest_tunnel.start_tunnel(8899, ttl_s=120)
        tok = res["url"].split("?guest=", 1)[1]

        # 1) Externo sin token -> 403
        st_no_tok, _, _ = self._raw_request("GET", "/", {"Host": "demo-mando.trycloudflare.com"})
        self.assertEqual(st_no_tok, 403)

        # 2) Externo con ?guest=tok -> 200 y Set-Cookie
        st_ok, hdrs, body = self._raw_request("GET", f"/?guest={tok}", {"Host": "demo-mando.trycloudflare.com"})
        self.assertEqual(st_ok, 200)
        self.assertIn(b"Mando TV", body)
        set_cookies = [v for k, v in hdrs if k.lower() == "set-cookie"]
        self.assertTrue(any(f"mando_guest={tok}" in c for c in set_cookies))

        status, _, _ = self._raw_request("GET", "/api/health", {
            "Host": "demo-mando.trycloudflare.com", "Cookie": "mando_guest=" + tok
        })
        self.assertEqual(status, 403)

        # 3) Externo con cookie accede a /api/status
        with patch.object(server, "_consultar_estado_lg", return_value={
            "lg_online": False, "lg_state": "standby", "lg_ip": "192.168.1.171",
            "lg_vol": 0, "lg_vol_max": 100, "lg_vol_supported": True,
            "lg_muted": False, "lg_backlight": 0, "lg_audio": "tv_speaker", "lg_app": "",
        }), patch.object(server, "_consultar_estado_xiaomi", return_value={
            "xiaomi_online": False, "xiaomi_state": "standby", "xiaomi_ip": "192.168.1.172",
            "xiaomi_vol": 0, "xiaomi_vol_max": 100, "xiaomi_muted": False,
            "xiaomi_audio_device": "speaker", "xiaomi_backlight": 0,
        }):
            server._cache_status = b""
            server._cache_status_ts = 0.0
            st_api, _, _ = self._raw_request(
                "GET",
                "/api/status?fresh=1",
                {"Host": "demo-mando.trycloudflare.com", "Cookie": f"mando_guest={tok}"},
            )
        self.assertEqual(st_api, 200)

        # 4) Rutas de administración/Siri bloqueadas desde el exterior incluso con token
        for admin_path in ("/api/guest/tunnel", "/siri", "/api/siri?action=status", "/api/shortcut?id=mando-tele"):
            st_adm, _, _ = self._raw_request(
                "GET",
                admin_path,
                {"Host": "demo-mando.trycloudflare.com", "Cookie": f"mando_guest={tok}"},
            )
            self.assertEqual(st_adm, 403, f"Expected 403 for external {admin_path}")

        # 5) LAN local y Tailscale directo siguen funcionando sin token
        st_lan, _, _ = self._raw_request("GET", "/api/guest/tunnel", {"Host": "192.168.1.158:8899"})
        self.assertEqual(st_lan, 200)
        st_ts, _, _ = self._raw_request("GET", "/api/guest/tunnel", {"Host": "100.108.212.124:8899"})
        self.assertEqual(st_ts, 200)
        st_ts_dns, _, _ = self._raw_request("GET", "/api/guest/tunnel", {"Host": "mac-pro-2014.tailb2834f.ts.net"})
        self.assertEqual(st_ts_dns, 200)

        # 6) Con cabecera Tailscale-Funnel-Request se trata como externo (403 sin token)
        st_funnel, _, _ = self._raw_request(
            "GET",
            "/",
            {"Host": "mac-pro-2014.tailb2834f.ts.net", "Tailscale-Funnel-Request": "?1"},
        )
        self.assertEqual(st_funnel, 403)


    def test_origen_y_peer(self):
        lan = {"Host": "localhost:8899"}
        for headers in ({"Origin": "null"}, {"Origin": "http://localhost:9000"}, {"Sec-Fetch-Site": "same-site"}):
            self.assertEqual(self._raw_request("GET", "/api/guest/tunnel", dict(lan, **headers))[0], 403)
        self.assertEqual(self._raw_request("GET", "/api/guest/tunnel", dict(lan, Origin="http://localhost:8899"))[0], 200)
        with patch.object(server.MandoHandler, "client_address", ("8.8.8.8", 123), create=True):
            self.assertEqual(self._raw_request("GET", "/api/guest/tunnel", lan)[0], 403)

    def test_post_invalido_no_abre_tunel(self):
        with patch.object(guest_tunnel, "start_tunnel") as start:
            for length, body in [("0", b""), ("1", b"{"), ("2", b"[]"), ("4", b"{}"), ("65537", b""), ("-1", b"")]:
                headers = {"Host": "localhost", "Content-Type": "application/json", "Content-Length": length}
                self.assertEqual(self._raw_request("POST", "/api/guest/tunnel", headers, body)[0], 400)
            start.assert_not_called()

    def test_orden_invalida_no_crea_hilo(self):
        with patch.object(server.threading, "Thread") as hilo:
            for query in ("cmd=cine&target=otro", "cmd=desconocido&target=lg"):
                self.assertEqual(self._raw_request("POST", "/api/action?" + query, {"Host": "localhost"})[0], 400)
            hilo.assert_not_called()

    def test_plazo_conjunto_sin_falso_exito(self):
        with patch.object(server.threading, "Thread") as hilo, patch.object(server.time, "monotonic", side_effect=[0, 0, 9]):
            self.assertEqual(server._ejecutar_paralelo(bool, bool), (False, False))
            self.assertEqual([c.kwargs["timeout"] for c in hilo.return_value.join.call_args_list], [10, 1])

    def test_get_action_no_ejecuta_ni_sin_origin(self):
        with patch.object(server.MandoHandler, "_handle_action") as action:
            status, headers, _ = self._raw_request("GET", "/api/action?cmd=apagar", {"Host": "localhost"})
            self.assertEqual(status, 405)
            self.assertIn(("Allow", "POST"), headers)
            action.assert_not_called()

    def test_get_con_cuerpo_cierra_conexion(self):
        for extra in ({"Content-Length": "1"}, {"Transfer-Encoding": "chunked"},
                      {"Content-Length": "0", "content-length": "0"}, {"Content-Length": "-1"}):
            status, headers, _ = self._raw_request("GET", "/", dict(extra, Host="localhost"), b"x")
            self.assertEqual(status, 400)
            self.assertIn(("Connection", "close"), headers)
        self.assertEqual(self._raw_request("GET", "/", {"Host": "localhost", "Content-Length": "0"})[0], 200)

    def test_iphone_zoom_y_accion_post(self):
        html = server._leer_web("index.html").decode()
        for field in ("studio-input", "studio-select"):
            self.assertRegex(html, r"\." + field + r"\s*\{[^}]*font-size:\s*16px;")
        self.assertNotRegex(html, r"maximum-scale|user-scalable=no")
        self.assertIn("touch-action: pan-y pinch-zoom", html)
        self.assertRegex(html, r"fetch\('/api/action',\s*\{\s*method: 'POST'")

    def test_csrf_cross_site_bloqueado_en_api(self):
        lan = {"Host": "192.168.1.158:8899"}
        with patch.object(server.MandoHandler, "ejecutar_comando") as ejecutar:
            st, _, _ = self._raw_request("GET", "/api/action?cmd=apagar&target=ambas", dict(lan, **{"Sec-Fetch-Site": "cross-site"}))
            st_post, _, _ = self._raw_request("POST", "/api/action?cmd=apagar&target=ambas", dict(lan, **{"Sec-Fetch-Site": "cross-site"}))
        self.assertEqual(st, 403)
        self.assertEqual(st_post, 403)
        ejecutar.assert_not_called()
        # La PWA (same-origin) y Atajos (sin cabecera) siguen funcionando
        st_same, _, _ = self._raw_request("GET", "/api/guest/tunnel", dict(lan, **{"Sec-Fetch-Site": "same-origin"}))
        st_none, _, _ = self._raw_request("GET", "/api/guest/tunnel", lan)
        self.assertEqual((st_same, st_none), (200, 200))

    def test_qr_se_genera_en_local_sin_servicios_externos(self):
        html = server._leer_web("index.html").decode("utf-8")
        self.assertNotIn("qrserver", html)
        self.assertIn('src="/qrcode.js"', html)
        st, hdrs, body = self._raw_request("GET", "/qrcode.js", {"Host": "192.168.1.158:8899"})
        self.assertEqual(st, 200)
        self.assertIn(b"var qrcode", body)

class TestConfigEnv(unittest.TestCase):
    def test_cargar_env_no_pisa_entorno_e_ignora_comentarios(self):
        with tempfile.TemporaryDirectory() as d:
            ruta = Path(d) / ".env"
            ruta.write_text('# comentario\nMANDO_T_A="1.2.3.4"\nMANDO_T_B=nuevo\nbasura\n', encoding="utf-8")
            with patch.dict("os.environ", {"MANDO_T_B": "previo"}, clear=False):
                config.cargar_env(str(ruta))
                config.cargar_env(str(Path(d) / "no-existe"))
                import os
                self.assertEqual(os.environ["MANDO_T_A"], "1.2.3.4")
                self.assertEqual(os.environ["MANDO_T_B"], "previo")

class TestSiriNaturalLanguage(unittest.TestCase):
    def test_parsear_frase_siri_15_casos(self):
        casos = [
            ("Pon Antena 3 en el salón", ("reproducir", "lg", "movistar", "Antena 3", "")),
            ("Pon LaLiga en el salón", ("reproducir", "lg", "movistar", "LaLiga", "")),
            ("Pon La 1 en el cuarto", ("reproducir", "xiaomi", "movistar", "La 1", "")),
            ("Pon Netflix en el cuarto", ("reproducir", "xiaomi", "netflix", "", "")),
            ("Busca Stranger Things en Netflix en el salón", ("reproducir", "lg", "netflix", "stranger things", "")),
            ("Pon música lo-fi en YouTube en el cuarto", ("reproducir", "xiaomi", "youtube", "musica lo fi", "")),
            ("Pon Stremio en el salón", ("reproducir", "lg", "stremio", "", "")),
            ("Pon SmartTube", ("reproducir", "xiaomi", "smarttube", "", "")),
            ("Sube volumen salón", ("vol_up", "lg", "", "", "")),
            ("Baja volumen cuarto", ("vol_down", "xiaomi", "", "", "")),
            ("Volumen al 20 en el cuarto", ("volumen", "xiaomi", "", "", "20")),
            ("Silencia el salón", ("silenciar", "lg", "", "", "")),
            ("Audio por barra en el salón", ("audio_sharp", "lg", "", "", "")),
            ("Modo noche 45 minutos en el salón", ("noche", "lg", "", "", "45")),
            ("Enciende el cuarto", ("encender", "xiaomi", "", "", "")),
            ("Apaga las dos teles", ("apagar", "ambas", "", "", "")),
            ("Pausa la tele", ("pausa", "ambas", "", "", "")),
            ("Estado de las teles", ("status", "ambas", "", "", "")),
        ]
        for frase, (act, tgt, plat, q, val) in casos:
            res = siri_nl.parsear_frase_siri(frase)
            self.assertEqual(res["action"], act, f"action mismatch for {frase!r}: {res}")
            self.assertEqual(res["target"], tgt, f"target mismatch for {frase!r}: {res}")
            self.assertEqual(res["platform"], plat, f"platform mismatch for {frase!r}: {res}")
            self.assertEqual(res["q"], q, f"q mismatch for {frase!r}: {res}")
            self.assertEqual(res["val"], val, f"val mismatch for {frase!r}: {res}")

    def test_api_siri_nl_endpoint_and_official_13_shortcuts(self):
        handler = server.MandoHandler.__new__(server.MandoHandler)
        handler.path = "/api/siri/nl?text=modo%20noche%2030%20minutos%20en%20el%20salon"
        handler.headers = {"Host": "localhost:8899"}
        out = io.BytesIO()
        handler.wfile = out
        handler.send_response = MagicMock()
        handler.send_header = MagicMock()
        handler.end_headers = MagicMock()
        with patch.object(server.lg, "lg_noche") as mock_noche:
            handler.do_GET()
        body = out.getvalue().decode("utf-8")
        self.assertIn("30 minutos", body)

        slugs = [
            "mando-tele", "lg-on", "lg-off", "xm-on", "xm-off", "ambas-off",
            "lg-noche", "xm-noche", "lg-sharp", "lg-volup", "lg-voldown",
            "ambas-pausa", "ambas-status",
        ]
        for sid in slugs:
            h = server.MandoHandler.__new__(server.MandoHandler)
            h.path = f"/api/shortcut?id={sid}"
            h.headers = {"Host": "localhost:8899"}
            o = io.BytesIO()
            h.wfile = o
            h.send_response = MagicMock()
            h.send_header = MagicMock()
            h.end_headers = MagicMock()
            h.do_GET()
            h.send_response.assert_called_with(200)
            self.assertGreater(len(o.getvalue()), 10000)


if __name__ == "__main__":
    unittest.main()
