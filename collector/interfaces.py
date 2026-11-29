"""Finds which connections (Wi-Fi, cable) are up, with their link details."""

import json
import os
import re
import subprocess
from dataclasses import dataclass, asdict

IW = "/usr/sbin/iw"


@dataclass
class Connection:
    interface: str
    connection: str                 # 'wifi' or 'cable'
    ipv4: str | None = None
    wifi_band: str | None = None
    wifi_freq_mhz: float | None = None
    wifi_signal_dbm: int | None = None
    wifi_link_mbps: float | None = None
    cable_speed_mbps: int | None = None

    def fields(self):
        """Columns stored with every reading."""
        d = asdict(self)
        d.pop("ipv4")
        return d

    def label(self):
        if self.connection == "wifi":
            bits = [self.wifi_band, f"{self.wifi_signal_dbm} dBm" if self.wifi_signal_dbm is not None else None,
                    f"{self.wifi_link_mbps:g} Mbit/s" if self.wifi_link_mbps else None]
            return f"Wi-Fi ({self.interface}: " + ", ".join(b for b in bits if b) + ")"
        sp = f"{self.cable_speed_mbps} Mbit/s" if self.cable_speed_mbps else "speed unknown"
        return f"cable ({self.interface}: {sp})"


NO_CONNECTION = {"interface": None, "connection": None, "wifi_band": None, "wifi_freq_mhz": None,
                 "wifi_signal_dbm": None, "wifi_link_mbps": None, "cable_speed_mbps": None}


def _run(cmd):
    try:
        return subprocess.run(cmd, capture_output=True, text=True, timeout=10).stdout
    except (OSError, subprocess.TimeoutExpired):
        return ""


def _read(path):
    try:
        with open(path) as f:
            return f.read().strip()
    except OSError:
        return None


def band_from_freq(freq_mhz):
    if freq_mhz is None:
        return None
    if freq_mhz < 3000:
        return "2.4 GHz"
    if freq_mhz < 5925:
        return "5 GHz"
    return "6 GHz"


def parse_iw_link(text):
    """Reads `iw dev <if> link`. Returns freq, signal (dBm) and transmit rate, or None."""
    if not text or "Not connected" in text:
        return None
    freq = re.search(r"freq:\s*([\d.]+)", text)
    sig = re.search(r"signal:\s*(-?\d+)\s*dBm", text)
    tx = re.search(r"tx bitrate:\s*([\d.]+)\s*MBit/s", text)
    f = float(freq.group(1)) if freq else None
    return {
        "wifi_freq_mhz": f,
        "wifi_band": band_from_freq(f),
        "wifi_signal_dbm": int(sig.group(1)) if sig else None,
        "wifi_link_mbps": float(tx.group(1)) if tx else None,
    }


def detect(sysfs="/sys/class/net", run=_run):
    """All connections that are up, have an IPv4 address and a default route.
    Wi-Fi comes first, then cable."""
    try:
        addrs = json.loads(run(["ip", "-j", "-4", "addr", "show"]) or "[]")
    except json.JSONDecodeError:
        addrs = []
    try:
        routes = json.loads(run(["ip", "-j", "-4", "route", "show", "default"]) or "[]")
    except json.JSONDecodeError:
        routes = []
    ipv4 = {}
    for a in addrs:
        for info in a.get("addr_info", []):
            if info.get("family") == "inet" and info.get("scope") != "host":
                ipv4.setdefault(a["ifname"], info["local"])
    has_default = {r.get("dev") for r in routes}

    found = []
    for name in sorted(os.listdir(sysfs)):
        base = os.path.join(sysfs, name)
        if name == "lo" or not os.path.exists(os.path.join(base, "device")):
            continue                      # loopback and virtual interfaces
        if _read(os.path.join(base, "operstate")) != "up":
            continue
        if name not in ipv4 or name not in has_default:
            continue
        if os.path.exists(os.path.join(base, "wireless")) or os.path.exists(os.path.join(base, "phy80211")):
            c = Connection(name, "wifi", ipv4[name])
            info = parse_iw_link(run([IW, "dev", name, "link"]))
            if info:
                for k, v in info.items():
                    setattr(c, k, v)
        else:
            c = Connection(name, "cable", ipv4[name])
            sp = _read(os.path.join(base, "speed"))
            try:
                c.cable_speed_mbps = int(sp) if sp and int(sp) > 0 else None
            except ValueError:
                pass
        found.append(c)
    found.sort(key=lambda c: (c.connection != "wifi", c.interface))
    return found
