"""Phase 10: the monitoring agent's pure parsing functions (the agent runs on client servers)."""

import importlib.util
import json
from pathlib import Path

import pytest

from app.core.config import get_settings

_path = Path(get_settings().ansible_dir) / "roles" / "monitoring" / "files" / "lp_agent.py"
_spec = importlib.util.spec_from_file_location("lp_agent", _path)
agent = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(agent)

STAT_1 = "cpu  100 0 50 800 50 0 0 0 0 0\ncpu0 100 0 50 800 50 0 0 0 0 0\n"
STAT_2 = "cpu  160 0 70 900 70 0 0 0 0 0\n"
MEMINFO = """MemTotal:        8000000 kB
MemFree:          500000 kB
MemAvailable:    6000000 kB
SwapTotal:       2000000 kB
SwapFree:        1500000 kB
"""
NETDEV = """Inter-|   Receive                                                |  Transmit
 face |bytes    packets errs drop fifo frame compressed multicast|bytes    packets errs drop fifo colls carrier compressed
    lo: 999999    10    0    0    0     0          0         0   999999    10    0    0    0     0       0          0
  eth0: 1000    10    0    0    0     0          0         0   2000    10    0    0    0     0       0          0
  ens5: 500     10    0    0    0     0          0         0   700     10    0    0    0     0       0          0
"""


def test_cpu_and_memory_parsing():
    p, c = agent.parse_cpu(STAT_1), agent.parse_cpu(STAT_2)
    assert p == (150, 1000) and c == (230, 1200)
    assert agent.cpu_percent(p, c) == 40.0  # 80 busy of 200 jiffies
    assert agent.cpu_percent(c, c) is None
    m = agent.parse_meminfo(MEMINFO)
    assert m == {"mem_total_mb": 7812.5, "mem_used_pct": 25.0, "swap_used_pct": 25.0}
    with pytest.raises(ValueError):
        agent.parse_cpu("intr 1 2 3")


def test_network_supervisor_mysql_and_redis_parsing():
    assert agent.parse_net(NETDEV) == (1500, 2700)  # loopback excluded
    ok = "frappe-bench-web:frappe-bench-frappe-web   RUNNING   pid 1, uptime 1:00:00\n"
    bad = ok + "frappe-bench-workers:frappe-bench-frappe-long-worker-0  FATAL  Exited too quickly\n"
    assert agent.parse_supervisor(ok) == {"up": True, "processes": 1, "not_running": []}
    assert agent.parse_supervisor(bad)["not_running"] == ["frappe-bench-frappe-long-worker-0"]
    assert agent.parse_supervisor("")["up"] is False
    handshake = b"\x5b\x00\x00\x00\x0a11.8.3-MariaDB-ubu2404\x00rest"
    assert agent.mysql_handshake_version(handshake) == "11.8.3-MariaDB-ubu2404"
    assert agent.mysql_handshake_version(b"\x05\x00\x00\x00\xffAccess denied") is None
    cfg = json.dumps({"redis_cache": "redis://127.0.0.1:13000", "redis_queue": "redis://10.0.0.11:11000"})
    assert agent.redis_ports(cfg) == [6379, 11000, 13000]
    assert agent.redis_ports(None) == [6379] and agent.redis_ports("not json") == [6379]


def test_services_by_role_and_version():
    assert agent.services_for(["web", "app", "db"]) == ["mariadb", "redis", "supervisor", "nginx"]
    assert agent.services_for(["db"]) == ["mariadb"]
    assert agent.services_for(["web"]) == ["nginx"]
    assert agent.VERSION
