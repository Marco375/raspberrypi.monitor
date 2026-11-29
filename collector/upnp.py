"""Reads the router's total traffic over UPnP (read-only: no settings are changed)."""

import re
import socket
import time
import urllib.request
import xml.etree.ElementTree as ET
from urllib.parse import urljoin

WANCIC = "urn:schemas-upnp-org:service:WANCommonInterfaceConfig:1"
NS = {"d": "urn:schemas-upnp-org:device-1-0"}


class RouterError(RuntimeError):
    pass


def discover(timeout=3.0):
    """Finds the router's description URL with an SSDP search."""
    msg = ("M-SEARCH * HTTP/1.1\r\nHOST: 239.255.255.250:1900\r\nMAN: \"ssdp:discover\"\r\n"
           f"MX: 2\r\nST: {WANCIC}\r\n\r\n").encode()
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM, socket.IPPROTO_UDP)
    try:
        s.setsockopt(socket.IPPROTO_IP, socket.IP_MULTICAST_TTL, 2)
        s.settimeout(timeout)
        s.sendto(msg, ("239.255.255.250", 1900))
        end = time.time() + timeout
        while time.time() < end:
            try:
                data, _ = s.recvfrom(65507)
            except socket.timeout:
                break
            m = re.search(r"(?im)^location:\s*(\S+)", data.decode(errors="replace"))
            if m:
                return m.group(1)
    finally:
        s.close()
    raise RouterError("no router answered the UPnP search")


def control_url(description_xml, base_url):
    """Finds the WANCommonInterfaceConfig control URL in the description."""
    root = ET.fromstring(description_xml)
    for svc in root.iter("{urn:schemas-upnp-org:device-1-0}service"):
        if (svc.findtext("d:serviceType", namespaces=NS) or "").strip() == WANCIC:
            return urljoin(base_url, (svc.findtext("d:controlURL", namespaces=NS) or "").strip())
    raise RouterError("the router doesn't offer traffic figures (no WANCommonInterfaceConfig)")


def soap_value(response_xml, name):
    m = re.search(rf"<{name}>\s*(\d+)\s*</{name}>", response_xml)
    if not m:
        raise RouterError(f"router reply had no {name}")
    return int(m.group(1))


def counter_delta(before, after, bits=32):
    """Bytes between two readings, allowing for the counter wrapping round."""
    if after >= before:
        return after - before
    return after + (1 << bits) - before if before < (1 << bits) else 0


class Router:
    def __init__(self, description_url=None, opener=None, timeout=5):
        self.description_url = description_url
        self.opener = opener or (lambda req: urllib.request.urlopen(req, timeout=timeout).read().decode())
        self._control = None

    def control(self):
        if not self._control:
            url = self.description_url or discover()
            self._control = control_url(self.opener(url), url)
        return self._control

    def _call(self, action):
        body = ('<?xml version="1.0"?><s:Envelope xmlns:s="http://schemas.xmlsoap.org/soap/envelope/" '
                's:encodingStyle="http://schemas.xmlsoap.org/soap/encoding/"><s:Body>'
                f'<u:{action} xmlns:u="{WANCIC}"/></s:Body></s:Envelope>')
        req = urllib.request.Request(self.control(), body.encode(), {
            "Content-Type": 'text/xml; charset="utf-8"', "SOAPAction": f'"{WANCIC}#{action}"'})
        try:
            return self.opener(req)
        except OSError as e:
            raise RouterError(f"router didn't answer {action}: {e}") from e

    def totals(self):
        rx = soap_value(self._call("GetTotalBytesReceived"), "NewTotalBytesReceived")
        tx = soap_value(self._call("GetTotalBytesSent"), "NewTotalBytesSent")
        return rx, tx

    def traffic_mbps(self, seconds, sleep=time.sleep, clock=time.monotonic):
        """Download, upload and total Mbps across the whole router over `seconds`."""
        a, t0 = self.totals(), clock()
        sleep(seconds)
        b, t1 = self.totals(), clock()
        dt = max(t1 - t0, 0.001)
        down = counter_delta(a[0], b[0]) * 8 / dt / 1e6
        up = counter_delta(a[1], b[1]) * 8 / dt / 1e6
        return down, up, down + up
