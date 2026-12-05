"""Collects dashboard metrics with a single SSH round-trip."""
from __future__ import annotations

from dataclasses import dataclass, field

from ..ssh_client import SSHSession

_SCRIPT = r"""
echo "##OS"; (. /etc/os-release 2>/dev/null && echo "$PRETTY_NAME") || echo unknown
echo "##KERNEL"; uname -r
echo "##HOST"; hostname
echo "##CORES"; nproc
echo "##CPU1"; head -1 /proc/stat
sleep 0.5
echo "##CPU2"; head -1 /proc/stat
echo "##MEM"; free -b | awk '/^Mem:/{print $2, $3, $7}'
echo "##SWAP"; free -b | awk '/^Swap:/{print $2, $3}'
echo "##DISK"; df -PB1 / | awk 'NR==2{print $2, $3}'
echo "##UPTIME"; cut -d' ' -f1 /proc/uptime
echo "##LOAD"; cut -d' ' -f1-3 /proc/loadavg
echo "##SERVICES"; systemctl list-units --type=service --state=running --no-legend --plain --no-pager 2>/dev/null | awk '{print $1}'
"""

_IP_SCRIPT = ("curl -fsS --max-time 5 https://api.ipify.org 2>/dev/null || "
              "wget -qO- --timeout=5 https://api.ipify.org 2>/dev/null || echo unknown")


@dataclass
class SystemInfo:
    os_name: str = "-"
    kernel: str = "-"
    hostname: str = "-"
    cores: int = 1
    cpu_percent: float = 0.0
    mem_total: int = 0
    mem_used: int = 0
    swap_total: int = 0
    swap_used: int = 0
    disk_total: int = 0
    disk_used: int = 0
    uptime_seconds: float = 0.0
    load: str = "-"
    services: list[str] = field(default_factory=list)

    @property
    def mem_percent(self) -> float:
        return 100 * self.mem_used / self.mem_total if self.mem_total else 0.0

    @property
    def disk_percent(self) -> float:
        return 100 * self.disk_used / self.disk_total if self.disk_total else 0.0


def _cpu_times(line: str) -> tuple[float, float]:
    parts = [float(x) for x in line.split()[1:9]]
    parts += [0.0] * (8 - len(parts))
    idle = parts[3] + parts[4]
    return sum(parts), idle


def parse(output: str) -> SystemInfo:
    sections: dict[str, list[str]] = {}
    cur = None
    for line in output.splitlines():
        if line.startswith("##"):
            cur = line[2:].strip()
            sections[cur] = []
        elif cur is not None and line.strip():
            sections[cur].append(line.strip())
    g = lambda k: (sections.get(k) or [""])[0]  # noqa: E731
    info = SystemInfo(os_name=g("OS") or "-", kernel=g("KERNEL") or "-", hostname=g("HOST") or "-")
    try:
        info.cores = int(g("CORES") or 1)
    except ValueError:
        pass
    try:
        t1, i1 = _cpu_times(g("CPU1"))
        t2, i2 = _cpu_times(g("CPU2"))
        dt = t2 - t1
        info.cpu_percent = max(0.0, min(100.0, 100.0 * (1 - (i2 - i1) / dt))) if dt > 0 else 0.0
    except (ValueError, IndexError):
        pass
    try:
        total, used, avail = (int(x) for x in g("MEM").split()[:3])
        info.mem_total, info.mem_used = total, total - avail
    except ValueError:
        pass
    try:
        info.swap_total, info.swap_used = (int(x) for x in g("SWAP").split()[:2])
    except ValueError:
        pass
    try:
        info.disk_total, info.disk_used = (int(x) for x in g("DISK").split()[:2])
    except ValueError:
        pass
    try:
        info.uptime_seconds = float(g("UPTIME"))
    except ValueError:
        pass
    info.load = g("LOAD") or "-"
    info.services = [s.removesuffix(".service") for s in sections.get("SERVICES", [])]
    return info


def collect(session: SSHSession) -> SystemInfo:
    res = session.run(_SCRIPT, timeout=30)
    return parse(res.stdout)


def public_ip(session: SSHSession) -> str:
    res = session.run(_IP_SCRIPT, timeout=15)
    return (res.stdout.strip().splitlines() or ["unknown"])[0]


def human_bytes(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024
    return f"{n:.1f} TB"


def human_uptime(seconds: float) -> str:
    s = int(seconds)
    d, s = divmod(s, 86400)
    h, s = divmod(s, 3600)
    m = s // 60
    parts = []
    if d:
        parts.append(f"{d}d")
    if d or h:
        parts.append(f"{h}h")
    parts.append(f"{m}m")
    return " ".join(parts)
