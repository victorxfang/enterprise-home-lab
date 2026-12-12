import json
import os
from pathlib import Path
import sys
import threading
import unittest
from unittest import mock
import urllib.error
import urllib.request

DASHBOARD = Path(__file__).resolve().parents[1]
os.environ["PVE_DASHBOARD_CONFIG"] = str(DASHBOARD / "config.example.json")
sys.path.insert(0, str(DASHBOARD))

import server  # noqa: E402

PROC_STAT = "cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 50 0 25 400 25 0 0 0 0 0\n"
PROC_NETDEV = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 1000 10 0 0 0 0 0 0 1000 10 0 0 0 0 0 0
 vmbr0: 123456 100 0 0 0 0 0 0 654321 90 0 0 0 0 0 0
"""
MEMINFO = """MemTotal:       16000000 kB
MemFree:         2000000 kB
MemAvailable:    6000000 kB
Buffers:          100000 kB
Cached:          4000000 kB
SwapTotal:       1000000 kB
SwapFree:         750000 kB
"""


class ParserTests(unittest.TestCase):
    def test_cpu_times_and_busy_percent(self):
        prev = server.parse_cpu_times(PROC_STAT)
        self.assertEqual(prev, (850, 1000))
        self.assertAlmostEqual(server.cpu_busy(prev, (900, 1200)), 75.0)
        self.assertEqual(server.cpu_busy(prev, prev), 0.0)

    def test_netdev_picks_the_configured_bridge(self):
        self.assertEqual(server.parse_netdev(PROC_NETDEV, "vmbr0"), (123456, 654321))
        self.assertIsNone(server.parse_netdev(PROC_NETDEV, "eth9"))

    def test_meminfo_used_excludes_reclaimable_memory(self):
        mem = server.parse_meminfo(MEMINFO)
        self.assertEqual(mem["used"], 10_000_000 * 1024)
        self.assertEqual(mem["cache"], 4_100_000 * 1024)
        self.assertEqual(mem["swap_used"], 250_000 * 1024)


class ConfigTests(unittest.TestCase):
    def test_example_config_loads_services_by_vmid(self):
        cfg = server.load_config(DASHBOARD / "config.example.json")
        self.assertEqual(cfg["port"], 8099)
        self.assertEqual(cfg["name"], "Home Lab")
        self.assertEqual(cfg["services"][101], [("Minecraft", "10.0.10.27", 25565)])


class AuthTests(unittest.TestCase):
    def test_loopback_always_allowed(self):
        self.assertTrue(server.authorized("127.0.0.1", "", ""))
        self.assertTrue(server.authorized("::1", "", "secret"))

    def test_remote_needs_matching_token(self):
        self.assertTrue(server.authorized("10.0.10.50", "secret", "secret"))
        self.assertFalse(server.authorized("10.0.10.50", "wrong", "secret"))
        self.assertFalse(server.authorized("10.0.10.50", "", "secret"))

    def test_remote_denied_when_no_token_configured(self):
        self.assertFalse(server.authorized("10.0.10.50", "", ""))


class HttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.httpd = server.ThreadingHTTPServer(("127.0.0.1", 0), server.Handler)
        cls.base = f"http://127.0.0.1:{cls.httpd.server_port}"
        threading.Thread(target=cls.httpd.serve_forever, daemon=True).start()

    @classmethod
    def tearDownClass(cls):
        cls.httpd.shutdown()
        cls.httpd.server_close()

    def test_stats_and_page(self):
        with urllib.request.urlopen(self.base + "/api/stats") as r:
            stats = json.loads(r.read())
            self.assertEqual(stats["node"], server.NODE)
            self.assertEqual(stats["name"], "Home Lab")
        with urllib.request.urlopen(self.base + "/") as r:
            self.assertIn(b"<html", r.read())

    def test_unknown_path_is_404(self):
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(self.base + "/etc/passwd")
        self.assertEqual(ctx.exception.code, 404)

    def test_display_post_from_loopback(self):
        with mock.patch.object(server, "set_display") as set_display, \
             mock.patch.object(server, "display_on", return_value=False):
            req = urllib.request.Request(self.base + "/api/display/off", method="POST")
            with urllib.request.urlopen(req) as r:
                self.assertEqual(json.loads(r.read()), {"display_on": False})
        set_display.assert_called_once_with(False)

    def test_display_post_rejected_when_unauthorized(self):
        with mock.patch.object(server, "set_display") as set_display, \
             mock.patch.object(server, "authorized", return_value=False):
            req = urllib.request.Request(self.base + "/api/display/on", method="POST")
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                urllib.request.urlopen(req)
        self.assertEqual(ctx.exception.code, 403)
        set_display.assert_not_called()


if __name__ == "__main__":
    unittest.main()
