import copy
import os
import sys

import pytest

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from collector import config, db as dbmod  # noqa: E402
from collector.interfaces import Connection  # noqa: E402

_BASE = config.load(os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "config", "settings.example.toml"))


@pytest.fixture
def settings(tmp_path):
    s = copy.deepcopy(_BASE)
    s["storage"]["data_dir"] = str(tmp_path / "data")
    return s


@pytest.fixture
def database(settings):
    d = dbmod.connect(config.db_path(settings))
    yield d
    d.close()


@pytest.fixture
def wifi():
    return Connection("wlan0", "wifi", "192.0.2.5", "5 GHz", 5220.0, -69, 260.0, None)


@pytest.fixture
def cable():
    return Connection("eth0", "cable", "192.0.2.6", cable_speed_mbps=1000)


class FakeClock:
    def __init__(self, t=1_800_000_000):
        self.t = t
        self.sleeps = []

    def now(self):
        return self.t

    def sleep(self, s):
        self.sleeps.append(s)
        self.t += s


@pytest.fixture
def clock():
    return FakeClock()
