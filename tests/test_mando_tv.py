"""Pruebas unitarias para mando-tv (Xiaomi ADB, Discovery, Streaming y Server)."""
import io
import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from mando_tv import discovery, server, streaming, timers, xiaomi


class TestXiaomiControl(unittest.TestCase):
    def setUp(self):
        xiaomi.invalidar_cache_xiaomi()
        xiaomi._adb_conectado = True
        xiaomi._adb_saneado = False
        xiaomi._wol_ts = 0.0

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

    def test_timer_xiaomi_runs_locally_on_host_without_adb(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = str(Path(tmp) / "xm.meta")
            with patch.object(xiaomi, "TIMER_FILE_XIAOMI_META", meta), \
                 patch.object(xiaomi, "cancelar_temporizador_xiaomi"), \
                 patch("subprocess.check_output", return_value="43210\n") as mock_co:
                xiaomi.programar_temporizador_xiaomi(45.0)
            cmd = mock_co.call_args[0][0]
            self.assertIn("sleep 2700", cmd)
            self.assertIn("apagar_xiaomi_si_despierta", cmd)
            with open(meta, "r", encoding="utf-8") as f:
                parts = f.read().strip().split(":")
            self.assertEqual(parts[0], "43210")
            self.assertEqual(parts[1], "2700")
            with patch.object(timers, "TIMER_FILE_XIAOMI_META", meta):
                restante = timers.obtener_tiempo_restante_timer("xiaomi")
            self.assertGreater(restante, 2690)
            self.assertLessEqual(restante, 2700)

    def test_apagar_xiaomi_si_despierta_uses_safe_sleep_and_cleans_meta(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = Path(tmp) / "xm.meta"
            meta.write_text("43210:2700:1000", encoding="utf-8")
            with patch.object(xiaomi, "TIMER_FILE_XIAOMI_META", str(meta)), \
                 patch.object(discovery, "resolver_ip_xiaomi", return_value="192.168.1.172"), \
                 patch.object(discovery, "puerto_abierto", return_value=True), \
                 patch.object(xiaomi, "ejecutar_adb_xiaomi") as mock_adb:
                xiaomi.apagar_xiaomi_si_despierta()
            self.assertFalse(meta.exists())
            mock_adb.assert_called_once()
            cmd = mock_adb.call_args[0][0]
            self.assertIn("mWakefulness=Awake", cmd)
            self.assertIn("input keyevent 223", cmd)
            self.assertNotIn("keyevent 26", cmd)

    def test_cancelar_temporizador_xiaomi_kills_local_pid_without_adb(self):
        with tempfile.TemporaryDirectory() as tmp:
            meta = Path(tmp) / "xm.meta"
            meta.write_text("99999:2700:1000", encoding="utf-8")
            with patch.object(xiaomi, "TIMER_FILE_XIAOMI_META", str(meta)), \
                 patch("subprocess.run") as mock_run:
                xiaomi.cancelar_temporizador_xiaomi(silencioso=True)
            self.assertFalse(meta.exists())
            mock_run.assert_called_once()
            self.assertIn("kill -9 99999", mock_run.call_args[0][0])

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


class TestDiscoveryAndStreaming(unittest.TestCase):
    def test_elegir_ip_por_mac_filters_foreign_devices(self):
        with patch.object(discovery, "obtener_ips_arp_por_mac", return_value=["192.168.1.172"]):
            chosen = discovery._elegir_ip_por_mac(["192.168.1.50", "192.168.1.172"], "50:e4:78:af:b2:e7")
        self.assertEqual(chosen, "192.168.1.172")

        with patch.object(discovery, "obtener_ips_arp_por_mac", return_value=["192.168.1.172"]):
            none_chosen = discovery._elegir_ip_por_mac(["192.168.1.50"], "50:e4:78:af:b2:e7")
        self.assertIsNone(none_chosen)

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

    def test_cmd_lanzar_xiaomi_uses_deeplink_search(self):
        cmd = streaming._cmd_lanzar_xiaomi("smarttube", "lofi chill")
        self.assertIn("android.intent.action.VIEW", cmd)
        self.assertIn("search_query=lofi+chill", cmd)
        self.assertIn("org.smarttube.stable", cmd)


class TestServerResilience(unittest.TestCase):
    def _call_do_get(self, path: str):
        handler = server.MandoHandler.__new__(server.MandoHandler)
        handler.path = path
        handler.headers = {"Host": "localhost:8899"}
        out = io.BytesIO()
        handler.wfile = out
        handler.send_response = MagicMock()
        handler.send_header = MagicMock()
        handler.end_headers = MagicMock()
        handler.do_GET()
        return json.loads(out.getvalue().decode("utf-8"))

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

    def test_api_action_rejects_lg_only_commands_on_xiaomi(self):
        data = self._call_do_get("/api/action?cmd=solo_audio&target=xiaomi")
        self.assertFalse(data["ok"])
        self.assertIn("LG", data["mensaje"])

    def test_api_action_noche_uses_custom_timer_label(self):
        with patch.object(server.MandoHandler, "ejecutar_comando"):
            d45 = self._call_do_get("/api/action?cmd=noche&target=lg&val=45")
            d0 = self._call_do_get("/api/action?cmd=noche&target=lg&val=0")
        self.assertTrue(d45["ok"])
        self.assertIn("45m", d45["mensaje"])
        self.assertTrue(d0["ok"])
        self.assertIn("Sin temp.", d0["mensaje"])

    def test_estado_xiaomi_transient_adb_error_preserves_on_state(self):
        xiaomi._info_cache = {"state": "on", "online": True, "volume": 40, "backlight": 60}
        xiaomi._info_cache_ts = 0.0
        xiaomi._adb_saneado = True
        with patch.object(discovery, "resolver_ip_xiaomi", return_value="192.168.1.172"), \
             patch.object(discovery, "puerto_abierto", return_value=True), \
             patch.object(xiaomi, "ejecutar_adb_xiaomi", return_value=None), \
             patch.object(xiaomi, "conectar_adb_xiaomi", return_value=False):
            info = xiaomi.estado_y_info_xiaomi()
        self.assertEqual(info["state"], "on")
        self.assertTrue(info["online"])

    def test_streaming_max_hbo_deeplink(self):
        cmd = streaming._cmd_lanzar_xiaomi("max", "the last of us")
        self.assertIn("com.wbd.stream", cmd)
        self.assertIn("play.max.com/search", cmd)


if __name__ == "__main__":
    unittest.main()
