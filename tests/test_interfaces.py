import json

from collector import interfaces

IW_LINK = """Connected to 00:11:22:33:44:55 (on wlan0)
	SSID: example
	freq: 5220.0
	RX: 1895463 bytes (2568 packets)
	TX: 210565 bytes (1429 packets)
	signal: -69 dBm
	rx bitrate: 292.5 MBit/s
	tx bitrate: 260.0 MBit/s
"""


def make_sysfs(tmp_path, ifaces):
    """ifaces: name -> dict(kind='wifi'|'cable'|'virtual', state='up', speed=None)"""
    root = tmp_path / "net"
    for name, o in ifaces.items():
        d = root / name
        d.mkdir(parents=True)
        (d / "operstate").write_text(o.get("state", "up") + "\n")
        if o["kind"] != "virtual":
            (d / "device").mkdir()
        if o["kind"] == "wifi":
            (d / "wireless").mkdir()
        if o.get("speed") is not None:
            (d / "speed").write_text(f"{o['speed']}\n")
    (root / "lo").mkdir(parents=True, exist_ok=True)
    (root / "lo" / "operstate").write_text("unknown\n")
    return str(root)


def fake_run(addrs, routes, iw=IW_LINK):
    def run(cmd):
        if cmd[:3] == ["ip", "-j", "-4"] and "addr" in cmd:
            return json.dumps([{"ifname": n, "addr_info": [{"family": "inet", "local": ip, "scope": "global"}]}
                               for n, ip in addrs.items()])
        if "route" in cmd:
            return json.dumps([{"dst": "default", "dev": d} for d in routes])
        if cmd[0].endswith("iw"):
            return iw
        return ""
    return run


def test_parse_iw_link():
    info = interfaces.parse_iw_link(IW_LINK)
    assert info == {"wifi_freq_mhz": 5220.0, "wifi_band": "5 GHz", "wifi_signal_dbm": -69, "wifi_link_mbps": 260.0}
    assert interfaces.parse_iw_link("Not connected.") is None


def test_band_from_freq():
    assert interfaces.band_from_freq(2437) == "2.4 GHz"
    assert interfaces.band_from_freq(5745) == "5 GHz"
    assert interfaces.band_from_freq(5955) == "6 GHz"


def test_wifi_only(tmp_path):
    sysfs = make_sysfs(tmp_path, {"wlan0": {"kind": "wifi"}, "eth0": {"kind": "cable", "state": "down", "speed": -1}})
    conns = interfaces.detect(sysfs, fake_run({"wlan0": "192.0.2.5"}, ["wlan0"]))
    assert [(c.interface, c.connection) for c in conns] == [("wlan0", "wifi")]
    c = conns[0]
    assert c.wifi_band == "5 GHz" and c.wifi_signal_dbm == -69 and c.wifi_link_mbps == 260.0
    assert "Wi-Fi" in c.label()


def test_cable_only(tmp_path):
    sysfs = make_sysfs(tmp_path, {"wlan0": {"kind": "wifi", "state": "down"}, "eth0": {"kind": "cable", "speed": 1000}})
    conns = interfaces.detect(sysfs, fake_run({"eth0": "192.0.2.6"}, ["eth0"]))
    assert [(c.interface, c.connection, c.cable_speed_mbps) for c in conns] == [("eth0", "cable", 1000)]
    assert conns[0].fields()["wifi_band"] is None


def test_both_wifi_first(tmp_path):
    sysfs = make_sysfs(tmp_path, {"eth0": {"kind": "cable", "speed": 1000}, "wlan0": {"kind": "wifi"}})
    conns = interfaces.detect(sysfs, fake_run({"eth0": "192.0.2.6", "wlan0": "192.0.2.5"}, ["eth0", "wlan0"]))
    assert [c.connection for c in conns] == ["wifi", "cable"]


def test_cable_plugged_in_without_address_is_ignored(tmp_path):
    sysfs = make_sysfs(tmp_path, {"eth0": {"kind": "cable", "speed": 1000}, "wlan0": {"kind": "wifi"}})
    conns = interfaces.detect(sysfs, fake_run({"wlan0": "192.0.2.5"}, ["wlan0"]))
    assert [c.connection for c in conns] == ["wifi"]


def test_virtual_and_no_connection(tmp_path):
    sysfs = make_sysfs(tmp_path, {"docker0": {"kind": "virtual"}, "wlan0": {"kind": "wifi", "state": "down"}})
    assert interfaces.detect(sysfs, fake_run({"docker0": "198.51.100.17"}, ["docker0"])) == []
