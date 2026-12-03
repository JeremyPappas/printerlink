"""Offline tests: no printers, no network, no keychain. Run: python -m unittest discover tests"""
import os, tempfile, unittest
from unittest import mock

os.environ["PRINTERLINK_HOME"] = tempfile.mkdtemp()

from printerlink import cloud, commands, config, report  # noqa: E402

PRINTER = {"serial": "00TEST0000000001", "name": "Test"}
REPORT = {"print": {
    "gcode_state": "RUNNING", "stg_cur": 0, "subtask_name": "Benchy", "mc_percent": 42, "mc_remaining_time": 17,
    "layer_num": 10, "total_layer_num": 100, "spd_lvl": 2, "fun": "3EC1AFFF9CFF",
    "device": {"extruder": {"info": [{"id": 0, "temp": (220 << 16) | 219}], "state": 0},
               "bed": {"info": {"temp": (60 << 16) | 59}}},
    "hms": [{"attr": 0x03000100, "code": 0x00010003}],
    "ams": {"ams": [{"id": "0", "humidity_raw": "31", "temp": "25.0",
                     "tray": [{"id": "0", "tray_type": "PLA", "tray_color": "FF0000FF", "remain": 80,
                               "nozzle_temp_min": "190", "nozzle_temp_max": "230"}, {"id": "1"}]}]},
}}


class Report(unittest.TestCase):
    def test_summary(self):
        cat = {"hms": {"0300010000010003": "The heatbed temperature is abnormal; the heater is over temperature."}}
        s = report.summarize(PRINTER, REPORT, cat)
        self.assertEqual(s["temps_c"]["nozzle"], {"now": 219, "target": 220})
        self.assertEqual(s["temps_c"]["bed"], {"now": 59, "target": 60})
        self.assertEqual(s["layer"], "10/100")
        self.assertEqual(s["ams"][0]["trays"][0]["material"], "PLA")
        self.assertTrue(s["ams"][0]["trays"][1]["empty"])
        self.assertEqual(s["issues"][0]["code"], "HMS_0300_0100_0001_0003")
        self.assertIn("heatbed", s["issues"][0]["text"])
        self.assertEqual(s["print_controls"], "locked: needs LAN Only + Developer Mode")  # bit 0x20000000 set
        md = report.markdown({"updated_local": "now", "updated_utc": "now", "printers": [{**s, "online": True}]})
        self.assertIn("Benchy", md)
        self.assertNotIn(PRINTER["serial"], md)

    def test_unlocked(self):
        r = {"print": dict(REPORT["print"], fun="1EC18FFF9CFF")}
        self.assertEqual(report.summarize(PRINTER, r)["print_controls"], "available")


class Commands(unittest.TestCase):
    def test_locked_refused_before_asking(self):
        with mock.patch.object(commands, "confirm") as c:
            self.assertIn("Developer Mode", commands.check_allowed("pause", {"print_controls": "locked: x"}))
            self.assertIsNone(commands.check_allowed("light_on", {"print_controls": "locked: x"}))
            c.assert_not_called()

    def test_no_tty_means_no(self):
        with mock.patch.object(commands.sys, "platform", "linux"), \
             mock.patch("builtins.open", side_effect=OSError):
            self.assertFalse(commands.confirm("Test", "stop"))

    def test_mac_dialog_must_return_button(self):
        fake = lambda out, rc=0: mock.Mock(returncode=rc, stdout=out)
        with mock.patch.object(commands.sys, "platform", "darwin"):
            with mock.patch.object(commands.subprocess, "run", return_value=fake("button returned:Send, gave up:false")):
                self.assertTrue(commands.confirm("Test", "pause"))
            with mock.patch.object(commands.subprocess, "run", return_value=fake("button returned:, gave up:true")):
                self.assertFalse(commands.confirm("Test", "pause"))
            with mock.patch.object(commands.subprocess, "run", return_value=fake("", 1)):  # Cancel
                self.assertFalse(commands.confirm("Test", "pause"))


class Cloud(unittest.TestCase):
    def test_code_flow_and_import(self):
        calls = []

        def http(method, url, body=None, headers=None):
            calls.append((method, url, body))
            if url.endswith("/login") and body.get("password"):
                return 200, {"loginType": "verifyCode"}, {}
            if url.endswith("/sendemail/code"):
                return 200, {}, {}
            if url.endswith("/login") and body.get("code") == "123456":
                return 200, {"accessToken": "tok"}, {}
            if url.endswith("/bind"):
                return 200, {"devices": [{"dev_id": "00test0000000001", "name": "Test", "dev_product_name": "P1S",
                                          "dev_access_code": "12345678"}]}, {}
            return 400, {"code": 2}, {}

        stored = {}
        with mock.patch.object(cloud, "_http", side_effect=http), \
             mock.patch.object(config, "set_secret", side_effect=lambda s, a, v: stored.__setitem__((s, a), v)):
            with self.assertRaises(cloud.NeedCode):
                cloud.login("a@example.com", "pw")
            tok = cloud.login("a@example.com", code="123456")
            found = cloud.import_devices(tok)
        self.assertEqual(found, [{"serial": "00TEST0000000001", "name": "Test", "model": "P1S"}])
        self.assertEqual(stored[(config.SERVICE, "00TEST0000000001")], "12345678")
        self.assertNotIn("12345678", open(config.path("printers.json")).read())


if __name__ == "__main__":
    unittest.main()
