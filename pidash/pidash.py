#!/usr/bin/env python3
"""pidash - A terminal overview and health dashboard for Raspberry Pi over SSH.

Zero external dependencies (Python 3 standard library only).
Supports interactive curses TUI and direct CLI commands for status & toggles.
"""

from __future__ import annotations

import argparse
import curses
import getpass
import json
import math
import os
import re
import shutil
import socket
import subprocess
import sys
import time
import textwrap
import unicodedata
from dataclasses import dataclass, field
from collections import deque
from typing import Dict, List, Optional, Tuple


# ---------------------------------------------------------------------------
# Data Models
# ---------------------------------------------------------------------------

@dataclass
class CpuStats:
    overall_pct: float = 0.0
    per_core_pct: List[float] = field(default_factory=list)
    freq_mhz: Optional[float] = None
    load_avg: Tuple[float, float, float] = (0.0, 0.0, 0.0)
    core_count: int = 4
    load_known: bool = False


@dataclass
class MemoryStats:
    total_mb: float = 0.0
    used_mb: float = 0.0
    free_mb: float = 0.0
    available_mb: float = 0.0
    cached_mb: float = 0.0
    buffers_mb: float = 0.0
    swap_total_mb: float = 0.0
    swap_used_mb: float = 0.0
    memory_known: bool = False
    swap_known: bool = False


@dataclass
class ThermalStats:
    cpu_temp_c: Optional[float] = None
    gpu_temp_c: Optional[float] = None
    throttled_flags: List[str] = field(default_factory=list)
    throttled_raw: Optional[str] = None
    core_volts: Optional[float] = None


@dataclass
class StorageMount:
    device: str
    mountpoint: str
    fstype: str
    total_gb: float
    used_gb: float
    avail_gb: float
    pct: float
    transport: str = ""  # e.g., usb, mmc, nvme
    label: str = ""
    usage_known: bool = True


@dataclass
class UsbDevice:
    bus: str
    device: str
    usb_id: str
    name: str


@dataclass
class NetworkInterface:
    name: str
    is_up: bool
    ip4: str = ""
    rx_kbps: float = 0.0
    tx_kbps: float = 0.0


@dataclass
class WifiStatus:
    enabled: Optional[bool] = None
    connected: bool = False
    ssid: str = ""
    signal_dbm: Optional[int] = None
    signal_pct: Optional[int] = None
    bitrate: str = ""
    interface: str = "wlan0"


@dataclass
class WifiNetwork:
    ssid: str
    signal_pct: int = 0
    security: str = ""
    freq: str = ""
    in_use: bool = False


@dataclass
class BluetoothStatus:
    enabled: Optional[bool] = None
    powered: Optional[bool] = None
    connected_devices: List[str] = field(default_factory=list)


@dataclass
class ProcessInfo:
    pid: int
    user: str
    cpu_pct: float
    mem_pct: float
    command: str


@dataclass
class SystemSnapshot:
    hostname: str = ""
    model: str = ""
    os_name: str = ""
    kernel: str = ""
    uptime_str: str = ""
    uptime_sec: float = 0.0
    cpu: CpuStats = field(default_factory=CpuStats)
    mem: MemoryStats = field(default_factory=MemoryStats)
    thermal: ThermalStats = field(default_factory=ThermalStats)
    mounts: List[StorageMount] = field(default_factory=list)
    usb_devices: List[UsbDevice] = field(default_factory=list)
    interfaces: List[NetworkInterface] = field(default_factory=list)
    wifi: WifiStatus = field(default_factory=WifiStatus)
    bluetooth: BluetoothStatus = field(default_factory=BluetoothStatus)
    processes: List[ProcessInfo] = field(default_factory=list)
    ssh_client_ip: str = ""
    sampled_at: Optional[float] = None  # monotonic seconds, not wall-clock
    collection_error: str = ""


# ---------------------------------------------------------------------------
# Shell / File Helpers
# ---------------------------------------------------------------------------

def _run(cmd: List[str], timeout: float = 1.5) -> Tuple[int, str, str]:
    try:
        proc = subprocess.run(
            cmd,
            capture_output=True,
            text=True,
            timeout=timeout,
            check=False,
        )
        return proc.returncode, proc.stdout.strip(), proc.stderr.strip()
    except (FileNotFoundError, subprocess.TimeoutExpired, OSError):
        return 127, "", ""


def _read_first(path: str) -> Optional[str]:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            return f.read().replace("\x00", "").strip()
    except OSError:
        return None


def format_uptime(seconds: float) -> str:
    s = int(max(0, seconds))
    days, rem = divmod(s, 86400)
    hours, rem = divmod(rem, 3600)
    mins, secs = divmod(rem, 60)
    parts = []
    if days:
        parts.append(f"{days}d")
    if hours or days:
        parts.append(f"{hours}h")
    parts.append(f"{mins}m")
    parts.append(f"{secs:02d}s")
    return " ".join(parts)


# ---------------------------------------------------------------------------
# System Collectors (Linux / Raspberry Pi OS)
# ---------------------------------------------------------------------------

class PiCollector:
    def __init__(self, demo: bool = False) -> None:
        self.demo = demo
        self._prev_cpu: Dict[str, Tuple[int, int]] = {}
        self._prev_net: Dict[str, Tuple[int, int, float]] = {}
        self._demo_bt_on = True
        self._demo_wifi_on = True
        self._demo_wifi_ssid = "Demo-5GHz"
        self._demo_tick = 0

    def collect(self, sort_by: str = "cpu") -> SystemSnapshot:
        if self.demo:
            return self._collect_demo(sort_by)

        snap = SystemSnapshot()
        snap.hostname = socket.gethostname()
        snap.model = (
            _read_first("/proc/device-tree/model")
            or _read_first("/sys/firmware/devicetree/base/model")
            or "Raspberry Pi / Linux"
        )
        snap.kernel = os.uname().release
        snap.os_name = self._get_os_name()
        snap.uptime_sec = self._get_uptime_sec()
        snap.uptime_str = format_uptime(snap.uptime_sec)
        snap.ssh_client_ip = os.environ.get("SSH_CLIENT", "").split(" ")[0]

        snap.cpu = self._collect_cpu()
        snap.mem = self._collect_mem()
        snap.thermal = self._collect_thermal()
        snap.mounts = self._collect_mounts()
        snap.usb_devices = self._collect_usb_devices()
        snap.interfaces = self._collect_net_interfaces()
        snap.wifi = self._collect_wifi()
        snap.bluetooth = self._collect_bluetooth()
        snap.processes = self._collect_processes(sort_by=sort_by)
        snap.sampled_at = time.monotonic()
        return snap

    def _get_os_name(self) -> str:
        raw = _read_first("/etc/os-release")
        if raw:
            for line in raw.splitlines():
                if line.startswith("PRETTY_NAME="):
                    return line.split("=", 1)[1].strip().strip('"')
        return os.uname().sysname

    def _get_uptime_sec(self) -> float:
        raw = _read_first("/proc/uptime")
        if raw:
            try:
                return float(raw.split()[0])
            except ValueError:
                pass
        return 0.0

    def _collect_cpu(self) -> CpuStats:
        stats = CpuStats(core_count=0)
        try:
            stats.load_avg = os.getloadavg()
            stats.load_known = True
        except OSError:
            pass

        raw = _read_first("/proc/stat")
        if raw:
            per_core: List[float] = []
            for line in raw.splitlines():
                if not line.startswith("cpu"):
                    continue
                parts = line.split()
                label = parts[0]
                if len(parts) < 5 or not all(x.isdigit() for x in parts[1:9]):
                    continue
                # Include steal, but not guest/guest_nice (already in user/nice).
                nums = [int(x) for x in parts[1:9]]
                idle = nums[3] + (nums[4] if len(nums) > 4 else 0)
                total = sum(nums)
                prev = self._prev_cpu.get(label)
                self._prev_cpu[label] = (total, idle)
                if prev is not None:
                    d_total = max(1, total - prev[0])
                    d_idle = max(0, idle - prev[1])
                    pct = max(0.0, min(100.0, 100.0 * (d_total - d_idle) / d_total))
                else:
                    pct = 0.0
                if label == "cpu":
                    stats.overall_pct = pct
                else:
                    per_core.append(pct)
            stats.per_core_pct = per_core
            if per_core:
                stats.core_count = len(per_core)

        freq_raw = _read_first("/sys/devices/system/cpu/cpu0/cpufreq/scaling_cur_freq")
        if freq_raw and freq_raw.isdigit():
            stats.freq_mhz = int(freq_raw) / 1000.0
        elif shutil.which("vcgencmd"):
            rc, out, _ = _run(["vcgencmd", "measure_clock", "arm"])
            if rc == 0 and "=" in out:
                try:
                    stats.freq_mhz = int(out.split("=", 1)[1]) / 1_000_000.0
                except ValueError:
                    pass
        return stats

    def _collect_mem(self) -> MemoryStats:
        mem = MemoryStats()
        raw = _read_first("/proc/meminfo")
        if not raw:
            return mem
        kv: Dict[str, float] = {}
        for line in raw.splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            values = v.strip().split()
            if not values:
                continue
            num_str = values[0]
            if num_str.isdigit():
                kv[k] = int(num_str) / 1024.0  # MiB

        mem.memory_known = "MemTotal" in kv and ("MemAvailable" in kv or "MemFree" in kv)
        mem.swap_known = "SwapTotal" in kv and "SwapFree" in kv
        mem.total_mb = kv.get("MemTotal", 0.0)
        mem.free_mb = kv.get("MemFree", 0.0)
        mem.available_mb = kv.get("MemAvailable", mem.free_mb)
        mem.buffers_mb = kv.get("Buffers", 0.0)
        mem.cached_mb = kv.get("Cached", 0.0) + kv.get("SReclaimable", 0.0)
        mem.used_mb = max(0.0, mem.total_mb - mem.available_mb)
        mem.swap_total_mb = kv.get("SwapTotal", 0.0)
        swap_free = kv.get("SwapFree", 0.0)
        mem.swap_used_mb = max(0.0, mem.swap_total_mb - swap_free)
        return mem

    def _collect_thermal(self) -> ThermalStats:
        th = ThermalStats()
        zone_raw = _read_first("/sys/class/thermal/thermal_zone0/temp")
        if zone_raw and zone_raw.lstrip("-").isdigit():
            th.cpu_temp_c = int(zone_raw) / 1000.0

        if shutil.which("vcgencmd"):
            rc, out, _ = _run(["vcgencmd", "measure_temp"])
            if rc == 0:
                m = re.search(r"temp=([0-9.]+)", out)
                if m:
                    th.gpu_temp_c = float(m.group(1))
                    if th.cpu_temp_c is None:
                        th.cpu_temp_c = th.gpu_temp_c

            rc, out, _ = _run(["vcgencmd", "get_throttled"])
            if rc == 0 and "=" in out:
                hex_val = out.split("=", 1)[1].strip()
                th.throttled_raw = hex_val
                try:
                    val = int(hex_val, 16)
                    flag_map = [
                        (0x1, "UNDER-VOLT NOW"),
                        (0x2, "FREQ CAPPED"),
                        (0x4, "THROTTLED NOW"),
                        (0x8, "SOFT TEMP LIMIT"),
                        (0x10000, "under-volt past"),
                        (0x20000, "freq-cap past"),
                        (0x40000, "throttled past"),
                        (0x80000, "soft-temp-limit past"),
                    ]
                    th.throttled_flags = [lbl for bit, lbl in flag_map if val & bit]
                except ValueError:
                    pass
            rc, out, _ = _run(["vcgencmd", "measure_volts", "core"])
            match = re.search(r"volt=([0-9.]+)", out) if rc == 0 else None
            if match:
                try:
                    th.core_volts = float(match.group(1))
                except ValueError:
                    pass
        return th

    def _collect_mounts(self) -> List[StorageMount]:
        mounts: List[StorageMount] = []
        # Try lsblk JSON for accurate USB/MMC/NVMe transport detection
        if shutil.which("lsblk"):
            rc, out, _ = _run(
                ["lsblk", "-J", "-b", "-o", "NAME,KNAME,MOUNTPOINT,FSTYPE,SIZE,FSUSED,FSAVAIL,TRAN,LABEL"]
            )
            if rc == 0 and out:
                try:
                    data = json.loads(out)
                    self._walk_lsblk(data.get("blockdevices", []), "", mounts)
                    if mounts:
                        return mounts
                except json.JSONDecodeError:
                    pass

        # Fallback: parse /proc/mounts + os.statvfs
        raw = _read_first("/proc/mounts")
        if raw:
            seen = set()
            valid_fs = {"ext4", "ext3", "vfat", "exfat", "ntfs", "fuseblk", "btrfs", "xfs", "f2fs"}
            for line in raw.splitlines():
                parts = line.split()
                if len(parts) < 3:
                    continue
                dev, mp, fstype = parts[0], parts[1], parts[2]
                # /proc/mounts escapes spaces/tabs/backslashes as octal sequences.
                mp = re.sub(r"\\([0-7]{3})", lambda m: chr(int(m.group(1), 8)), mp)
                if fstype not in valid_fs or mp in seen:
                    continue
                if mp.startswith(("/snap", "/var/lib/docker")):
                    continue
                seen.add(mp)
                try:
                    st = os.statvfs(mp)
                    total = (st.f_blocks * st.f_frsize) / (1024 ** 3)
                    avail = (st.f_bavail * st.f_frsize) / (1024 ** 3)
                    used = max(0.0, total - (st.f_bfree * st.f_frsize) / (1024 ** 3))
                    pct = (used / total * 100.0) if total > 0 else 0.0
                    tran = "mmc" if "mmcblk" in dev else ("usb" if "/dev/sd" in dev else "")
                    mounts.append(
                        StorageMount(
                            device=dev,
                            mountpoint=mp,
                            fstype=fstype,
                            total_gb=total,
                            used_gb=used,
                            avail_gb=avail,
                            pct=pct,
                            transport=tran,
                        )
                    )
                except OSError:
                    continue
        return mounts

    def _walk_lsblk(
        self, nodes: List[dict], parent_tran: str, out: List[StorageMount]
    ) -> None:
        for node in nodes:
            tran = (node.get("tran") or parent_tran or "").lower()
            mp = node.get("mountpoint")
            if mp and not mp.startswith(("/snap", "/var/lib/docker")):
                usage_known = True
                try:
                    st = os.statvfs(mp)
                    total = (st.f_blocks * st.f_frsize) / (1024 ** 3)
                    avail = (st.f_bavail * st.f_frsize) / (1024 ** 3)
                    used = max(0.0, total - (st.f_bfree * st.f_frsize) / (1024 ** 3))
                    pct = (used / total * 100.0) if total > 0 else 0.0
                except OSError:
                    usage_known = node.get("fsused") is not None and node.get("fsavail") is not None
                    total = int(node.get("size") or 0) / (1024 ** 3)
                    used = int(node.get("fsused") or 0) / (1024 ** 3)
                    avail = int(node.get("fsavail") or 0) / (1024 ** 3)
                    pct = (used / total * 100.0) if total > 0 else 0.0

                kname = node.get("kname") or node.get("name") or ""
                if not tran:
                    if "mmcblk" in kname:
                        tran = "mmc"
                    elif "nvme" in kname:
                        tran = "nvme"
                    elif kname.startswith("sd"):
                        tran = "usb"
                out.append(
                    StorageMount(
                        device=f"/dev/{kname}" if kname else "",
                        mountpoint=mp,
                        fstype=node.get("fstype") or "",
                        total_gb=total,
                        used_gb=used,
                        avail_gb=avail,
                        pct=pct,
                        transport=tran,
                        label=node.get("label") or "",
                        usage_known=usage_known,
                    )
                )
            if node.get("children"):
                self._walk_lsblk(node["children"], tran, out)

    def _collect_usb_devices(self) -> List[UsbDevice]:
        devices: List[UsbDevice] = []
        if not shutil.which("lsusb"):
            return devices
        rc, out, _ = _run(["lsusb"])
        if rc != 0:
            return devices
        for line in out.splitlines():
            # Bus 002 Device 002: ID 0781:5583 SanDisk Corp. Ultra Fit
            m = re.match(
                r"Bus\s+(\d+)\s+Device\s+(\d+):\s+ID\s+([0-9a-fA-F:]+)\s*(.*)", line
            )
            if m:
                name = m.group(4).strip() or "USB Device"
                if "root hub" in name.lower():
                    continue
                devices.append(
                    UsbDevice(
                        bus=m.group(1),
                        device=m.group(2),
                        usb_id=m.group(3),
                        name=name,
                    )
                )
        return devices

    def _collect_net_interfaces(self) -> List[NetworkInterface]:
        ifaces: List[NetworkInterface] = []
        now = time.monotonic()
        raw = _read_first("/proc/net/dev")
        net_bytes: Dict[str, Tuple[int, int]] = {}
        if raw:
            for line in raw.splitlines()[2:]:
                if ":" not in line:
                    continue
                name, rest = line.split(":", 1)
                name = name.strip()
                if name == "lo":
                    continue
                cols = rest.split()
                if len(cols) >= 9:
                    net_bytes[name] = (int(cols[0]), int(cols[8]))

        # Get IPv4 addresses via `ip -4 -o addr show`
        ip_map: Dict[str, str] = {}
        if shutil.which("ip"):
            rc, out, _ = _run(["ip", "-4", "-o", "addr", "show"])
            if rc == 0:
                for line in out.splitlines():
                    m = re.search(r"^\d+:\s+(\S+)\s+inet\s+([0-9.]+/\d+)", line)
                    if m and m.group(1) != "lo":
                        ip_map[m.group(1)] = m.group(2)

        all_names = sorted(set(net_bytes.keys()) | set(ip_map.keys()))
        for name in all_names:
            oper = _read_first(f"/sys/class/net/{name}/operstate")
            is_up = (oper == "up") or (name in ip_map)
            rx_kbps, tx_kbps = 0.0, 0.0
            if name in net_bytes:
                rx_b, tx_b = net_bytes[name]
                prev = self._prev_net.get(name)
                self._prev_net[name] = (rx_b, tx_b, now)
                if prev is not None:
                    dt = max(0.1, now - prev[2])
                    rx_kbps = max(0.0, (rx_b - prev[0]) / 1024.0 / dt)
                    tx_kbps = max(0.0, (tx_b - prev[1]) / 1024.0 / dt)
            ifaces.append(
                NetworkInterface(
                    name=name,
                    is_up=is_up,
                    ip4=ip_map.get(name, ""),
                    rx_kbps=rx_kbps,
                    tx_kbps=tx_kbps,
                )
            )
        return ifaces

    def _collect_wifi(self) -> WifiStatus:
        wf = WifiStatus()
        # Check rfkill for wifi
        wf.enabled = _rfkill_is_unblocked("wlan")

        if shutil.which("iwgetid"):
            rc, out, _ = _run(["iwgetid", "-r"])
            if rc == 0 and out:
                wf.connected = True
                wf.ssid = out

        if shutil.which("iwconfig"):
            rc, out, _ = _run(["iwconfig"])
            if rc == 0:
                for block in out.split("\n\n"):
                    if "IEEE 802.11" in block:
                        iface_m = re.match(r"^(\S+)", block)
                        if iface_m:
                            wf.interface = iface_m.group(1)
                        essid_m = re.search(r'ESSID:"([^"]*)"', block)
                        if essid_m and essid_m.group(1):
                            wf.connected = True
                            wf.ssid = essid_m.group(1)
                        sig_m = re.search(r"Signal level=(-?\d+)\s*dBm", block)
                        if sig_m:
                            wf.signal_dbm = int(sig_m.group(1))
                            # Map -90..-30 dBm to 0..100%
                            wf.signal_pct = max(0, min(100, int((wf.signal_dbm + 90) * 100 / 60)))
                        rate_m = re.search(r"Bit Rate=([0-9.]+\s*\S+)", block)
                        if rate_m:
                            wf.bitrate = rate_m.group(1)
                        break

        if (not wf.ssid or wf.signal_pct is None) and shutil.which("nmcli"):
            rc, out, _ = _run(["nmcli", "-t", "-f", "ACTIVE,SSID,SIGNAL", "dev", "wifi", "list", "--rescan", "no"])
            if rc == 0:
                for line in out.splitlines():
                    if not line.startswith("yes:"):
                        continue
                    parts = _split_nmcli_terse(line)
                    ssid = parts[1] if len(parts) > 1 else ""
                    if wf.ssid and ssid != wf.ssid:
                        continue
                    wf.connected = True
                    wf.ssid = ssid
                    if len(parts) > 2 and re.fullmatch(r"[0-9]{1,3}", parts[2]):
                        signal = int(parts[2])
                        if 0 <= signal <= 100:
                            wf.signal_pct = signal
                    break

        if wf.connected:
            wf.enabled = True
        elif wf.enabled is None and shutil.which("nmcli"):
            rc, out, _ = _run(["nmcli", "radio", "wifi"])
            if rc == 0 and out.strip().lower() in ("enabled", "disabled"):
                wf.enabled = out.strip().lower() == "enabled"
        return wf

    def _collect_bluetooth(self) -> BluetoothStatus:
        bt = BluetoothStatus()
        bt.enabled = _rfkill_is_unblocked("bluetooth")
        if shutil.which("bluetoothctl"):
            rc, out, _ = _run(["bluetoothctl", "show"], timeout=1.0)
            if rc == 0:
                for line in out.splitlines():
                    if "Powered:" in line:
                        bt.powered = "yes" in line.lower()
                        if bt.enabled is None:
                            bt.enabled = bt.powered
            if bt.powered or bt.enabled:
                rc, out, _ = _run(["bluetoothctl", "devices", "Connected"], timeout=1.0)
                if rc == 0 and out:
                    for line in out.splitlines():
                        # Device AA:BB:CC:DD:EE:FF Name
                        parts = line.split(" ", 2)
                        if len(parts) == 3 and parts[0] == "Device":
                            bt.connected_devices.append(parts[2])
        return bt

    def _collect_processes(self, sort_by: str = "cpu", limit: int = 25) -> List[ProcessInfo]:
        sort_flag = "-%mem" if sort_by == "mem" else ("pid" if sort_by == "pid" else "-%cpu")
        rc, out, _ = _run(["ps", "-eo", "pid,user,%cpu,%mem,args", "--sort", sort_flag])
        if rc != 0:
            return []
        procs: List[ProcessInfo] = []
        for line in out.splitlines()[1 : limit + 1]:
            parts = line.split(None, 4)
            if len(parts) < 5:
                continue
            try:
                procs.append(
                    ProcessInfo(
                        pid=int(parts[0]),
                        user=parts[1],
                        cpu_pct=float(parts[2]),
                        mem_pct=float(parts[3]),
                        command=parts[4],
                    )
                )
            except ValueError:
                continue
        return procs

    def _collect_demo(self, sort_by: str) -> SystemSnapshot:
        import math

        self._demo_tick += 1
        t = self._demo_tick
        snap = SystemSnapshot(
            hostname="raspberrypi",
            model="Raspberry Pi 4 Model B Rev 1.5 (8GB)",
            os_name="Debian GNU/Linux 12 (bookworm)",
            kernel="6.6.51+rpt-rpi-v8",
            uptime_sec=128430 + t,
            uptime_str=format_uptime(128430 + t),
            ssh_client_ip="192.0.2.42",
            sampled_at=time.monotonic(),
        )
        c0 = 24.0 + 18.0 * abs(math.sin(t * 0.4))
        c1 = 15.0 + 12.0 * abs(math.cos(t * 0.3))
        c2 = 38.0 + 25.0 * abs(math.sin(t * 0.2 + 1.0))
        c3 = 10.0 + 8.0 * abs(math.cos(t * 0.5))
        snap.cpu = CpuStats(
            overall_pct=(c0 + c1 + c2 + c3) / 4.0,
            per_core_pct=[c0, c1, c2, c3],
            freq_mhz=1500.0,
            load_avg=(0.84, 0.72, 0.65),
            core_count=4,
            load_known=True,
        )
        snap.mem = MemoryStats(
            total_mb=7808.0,
            used_mb=2140.0 + (t % 5) * 12.0,
            free_mb=4100.0,
            available_mb=5668.0,
            cached_mb=1320.0,
            buffers_mb=248.0,
            swap_total_mb=200.0,
            swap_used_mb=0.0,
            memory_known=True,
            swap_known=True,
        )
        snap.thermal = ThermalStats(
            cpu_temp_c=49.5 + 1.8 * math.sin(t * 0.25),
            gpu_temp_c=49.8,
            throttled_flags=[],
            throttled_raw="0x0",
            core_volts=0.84,
        )
        snap.mounts = [
            StorageMount("/dev/mmcblk0p2", "/", "ext4", 58.2, 18.4, 36.8, 31.6, "mmc", "rootfs"),
            StorageMount("/dev/mmcblk0p1", "/boot/firmware", "vfat", 0.5, 0.1, 0.4, 20.0, "mmc", "bootfs"),
            StorageMount("/dev/sda1", "/media/usb1", "exfat", 119.2, 64.5, 54.7, 54.1, "usb", "BACKUP_128G"),
            StorageMount("/dev/sdb1", "/media/usb2", "ext4", 931.5, 412.0, 472.0, 44.2, "usb", "MEDIA_1TB"),
        ]
        snap.usb_devices = [
            UsbDevice("002", "002", "0781:5583", "Example USB flash drive"),
            UsbDevice("002", "003", "1058:2620", "Example external drive"),
            UsbDevice("001", "003", "046d:c52b", "Example wireless receiver"),
        ]
        snap.interfaces = [
            NetworkInterface("wlan0", self._demo_wifi_on, "192.0.2.105/24" if self._demo_wifi_on else "", 142.3 if self._demo_wifi_on else 0.0, 38.7 if self._demo_wifi_on else 0.0),
            NetworkInterface("eth0", False, "", 0.0, 0.0),
        ]
        snap.wifi = WifiStatus(
            enabled=self._demo_wifi_on,
            connected=self._demo_wifi_on,
            ssid=self._demo_wifi_ssid if self._demo_wifi_on else "",
            signal_dbm=-54 if self._demo_wifi_on else None,
            signal_pct=60 if self._demo_wifi_on else None,
            bitrate="433.3 Mb/s" if self._demo_wifi_on else "",
            interface="wlan0",
        )
        snap.bluetooth = BluetoothStatus(
            enabled=self._demo_bt_on,
            powered=self._demo_bt_on,
            connected_devices=["Demo keyboard", "Demo headset"] if self._demo_bt_on else [],
        )
        procs = [
            ProcessInfo(1024, "pi", 14.2, 1.8, "python3 /usr/local/bin/pidash"),
            ProcessInfo(812, "root", 8.5, 2.4, "/usr/bin/dockerd -H fd://"),
            ProcessInfo(1432, "pi", 4.1, 3.2, "node /srv/example/server.js"),
            ProcessInfo(619, "pi", 2.3, 0.6, "sshd: pi@pts/0"),
            ProcessInfo(401, "systemd+", 0.8, 0.4, "/lib/systemd/systemd-journald"),
            ProcessInfo(512, "avahi", 0.3, 0.2, "avahi-daemon: running [raspberrypi.local]"),
        ]
        if sort_by == "mem":
            procs.sort(key=lambda p: p.mem_pct, reverse=True)
        elif sort_by == "pid":
            procs.sort(key=lambda p: p.pid)
        else:
            procs.sort(key=lambda p: p.cpu_pct, reverse=True)
        snap.processes = procs
        return snap


# ---------------------------------------------------------------------------
# Radio / Hardware Toggles (Bluetooth & Wi-Fi)
# ---------------------------------------------------------------------------

def _rfkill_is_unblocked(kind: str) -> Optional[bool]:
    if not shutil.which("rfkill"):
        return None
    rc, out, _ = _run(["rfkill", "-J"])
    if rc == 0 and out:
        try:
            data = json.loads(out)
            entries = data.get("rfkilldevices", data.get("", []))
            for dev in entries:
                t = (dev.get("type") or "").lower()
                if kind in t:
                    soft = (dev.get("soft") or "").lower()
                    hard = (dev.get("hard") or "").lower()
                    return soft == "unblocked" and hard == "unblocked"
        except json.JSONDecodeError:
            pass
    rc, out, _ = _run(["rfkill", "list", kind])
    if rc == 0 and out:
        soft_blocked = "Soft blocked: yes" in out
        hard_blocked = "Hard blocked: yes" in out
        return not (soft_blocked or hard_blocked)
    return None


def toggle_bluetooth(target: str = "toggle", collector: Optional[PiCollector] = None) -> Tuple[bool, str]:
    """target: 'on', 'off', or 'toggle'."""
    if collector and collector.demo:
        if target == "on":
            collector._demo_bt_on = True
        elif target == "off":
            collector._demo_bt_on = False
        else:
            collector._demo_bt_on = not collector._demo_bt_on
        state = "ON" if collector._demo_bt_on else "OFF"
        return True, f"[DEMO] Bluetooth turned {state}"

    has_rfkill = bool(shutil.which("rfkill"))
    has_btctl = bool(shutil.which("bluetoothctl"))
    if not has_rfkill and not has_btctl:
        return False, "Neither rfkill nor bluetoothctl found on system"

    current = _rfkill_is_unblocked("bluetooth")
    if has_btctl:
        rc, out, _ = _run(["bluetoothctl", "show"], timeout=1.0)
        powered = re.search(r"Powered:\s*(yes|no)", out) if rc == 0 else None
        if powered:
            current = powered.group(1) == "yes"
    if target == "toggle" and current is None:
        return False, "Bluetooth state unavailable; use an explicit on/off action"
    want_on = not current if target == "toggle" else target == "on"
    errors: List[str] = []
    succeeded = False
    if has_rfkill:
        action = "unblock" if want_on else "block"
        rc, _, err = _run(["rfkill", action, "bluetooth"])
        if rc != 0:
            rc, _, err = _run(["sudo", "-n", "rfkill", action, "bluetooth"])
        if rc != 0:
            errors.append(err or "rfkill failed")
        else:
            succeeded = True
    if has_btctl:
        rc, _, err = _run(["bluetoothctl", "power", "on" if want_on else "off"], timeout=2.5)
        if rc != 0:
            errors.append(err or "bluetoothctl failed")
        else:
            succeeded = True
    if errors or not succeeded:
        return False, "Bluetooth action failed: " + "; ".join(errors or ["no controller responded"])
    # Successful commands are not proof of final hardware state.
    return True, f"Bluetooth {'ON' if want_on else 'OFF'} request accepted"


def toggle_wifi(target: str = "toggle", collector: Optional[PiCollector] = None) -> Tuple[bool, str]:
    """target: 'on', 'off', or 'toggle'."""
    if collector and collector.demo:
        if target == "on":
            collector._demo_wifi_on = True
        elif target == "off":
            collector._demo_wifi_on = False
        else:
            collector._demo_wifi_on = not collector._demo_wifi_on
        state = "ON" if collector._demo_wifi_on else "OFF"
        return True, f"[DEMO] Wi-Fi turned {state}"

    current = _rfkill_is_unblocked("wlan")
    if target == "toggle":
        # NetworkManager may be present without rfkill. Do not repeatedly turn
        # an already-enabled radio on just because its state was unavailable.
        if current is None and shutil.which("nmcli"):
            rc, out, _ = _run(["nmcli", "radio", "wifi"])
            if rc == 0 and out.strip().lower() in ("enabled", "disabled"):
                current = out.strip().lower() == "enabled"
        if current is None:
            return False, "Wi-Fi state unavailable; use an explicit on/off action"
        want_on = not current
    else:
        want_on = target == "on"

    if shutil.which("nmcli"):
        rc, _, err = _run(["nmcli", "radio", "wifi", "on" if want_on else "off"], timeout=3.0)
        if rc == 0:
            return True, f"Wi-Fi turned {'ON' if want_on else 'OFF'} (nmcli)"

    if shutil.which("rfkill"):
        action = "unblock" if want_on else "block"
        rc, _, err = _run(["rfkill", action, "wifi"])
        if rc != 0:
            rc, _, err = _run(["sudo", "-n", "rfkill", action, "wifi"])
        if rc == 0:
            return True, f"Wi-Fi turned {'ON' if want_on else 'OFF'} (rfkill)"
        return False, f"Wi-Fi toggle failed: {err or 'permission denied (try sudo)'}"

    return False, "Neither nmcli nor rfkill found on system"


def _split_nmcli_terse(line: str) -> List[str]:
    """Split an `nmcli -t` line on unescaped colons."""
    parts: List[str] = []
    buf: List[str] = []
    i = 0
    while i < len(line):
        ch = line[i]
        if ch == "\\" and i + 1 < len(line):
            buf.append(line[i + 1])
            i += 2
        elif ch == ":":
            parts.append("".join(buf))
            buf = []
            i += 1
        else:
            buf.append(ch)
            i += 1
    parts.append("".join(buf))
    return parts


def scan_wifi_networks(
    collector: Optional[PiCollector] = None, rescan: bool = True
) -> Tuple[bool, List[WifiNetwork], str]:
    """Scan for nearby wireless networks and return (ok, networks, message)."""
    if collector and collector.demo:
        active = collector._demo_wifi_ssid if collector._demo_wifi_on else ""
        nets = [
            WifiNetwork("Demo-5GHz", 82, "WPA2", "5180 MHz", in_use=(active == "Demo-5GHz")),
            WifiNetwork("Demo-2GHz", 91, "WPA2", "2437 MHz", in_use=(active == "Demo-2GHz")),
            WifiNetwork("Demo-Hotspot", 68, "WPA2/WPA3", "2412 MHz", in_use=(active == "Demo-Hotspot")),
            WifiNetwork("Demo-Other", 42, "WPA2", "2462 MHz", in_use=(active == "Demo-Other")),
            WifiNetwork("Demo-Guest", 35, "Open", "2412 MHz", in_use=(active == "Demo-Guest")),
        ]
        nets.sort(key=lambda n: (not n.in_use, -n.signal_pct, n.ssid))
        return True, nets, f"[DEMO] Found {len(nets)} networks"

    if shutil.which("nmcli"):
        cmd = ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,FREQ", "dev", "wifi", "list"]
        if rescan:
            cmd.extend(["--rescan", "yes"])
        rc, out, err = _run(cmd, timeout=8.0)
        if rc != 0 and rescan:
            # Retry without --rescan yes if cached list works
            rc, out, err = _run(
                ["nmcli", "-t", "-f", "IN-USE,SSID,SIGNAL,SECURITY,FREQ", "dev", "wifi", "list"],
                timeout=4.0,
            )
        if rc == 0:
            by_ssid: Dict[str, WifiNetwork] = {}
            for line in out.splitlines():
                cols = _split_nmcli_terse(line)
                if len(cols) < 4:
                    continue
                in_use = cols[0].strip() == "*"
                ssid = cols[1].strip()
                if not ssid:
                    continue
                sig = int(cols[2]) if cols[2].strip().isdigit() else 0
                sec = cols[3].strip() or "Open"
                if sec == "--":
                    sec = "Open"
                freq = cols[4].strip() if len(cols) > 4 else ""
                prev = by_ssid.get(ssid)
                if prev is None or in_use or (not prev.in_use and sig > prev.signal_pct):
                    by_ssid[ssid] = WifiNetwork(
                        ssid=ssid,
                        signal_pct=max(0, min(100, sig)),
                        security=sec,
                        freq=freq,
                        in_use=in_use,
                    )
            nets = sorted(by_ssid.values(), key=lambda n: (not n.in_use, -n.signal_pct, n.ssid))
            return True, nets, f"Found {len(nets)} wireless network(s)"
        return False, [], f"Wi-Fi scan failed: {err or 'nmcli error'}"

    if shutil.which("iwlist"):
        rc, out, err = _run(["iwlist", "wlan0", "scan"], timeout=8.0)
        if rc != 0:
            rc, out, err = _run(["sudo", "-n", "iwlist", "wlan0", "scan"], timeout=8.0)
        if rc == 0 and out:
            by_ssid_iw: Dict[str, WifiNetwork] = {}
            for cell in out.split("Cell "):
                essid_m = re.search(r'ESSID:"([^"]+)"', cell)
                if not essid_m:
                    continue
                ssid = essid_m.group(1).strip()
                if not ssid:
                    continue
                sig_pct = 0
                dbm_m = re.search(r"Signal level=(-?\d+)\s*dBm", cell)
                if dbm_m:
                    dbm = int(dbm_m.group(1))
                    sig_pct = max(0, min(100, int((dbm + 90) * 100 / 60)))
                else:
                    qual_m = re.search(r"Quality=(\d+)/(\d+)", cell)
                    if qual_m and int(qual_m.group(2)) > 0:
                        sig_pct = int(int(qual_m.group(1)) * 100 / int(qual_m.group(2)))
                enc = "WPA/WPA2" if "Encryption key:on" in cell else "Open"
                freq_m = re.search(r"Frequency:([0-9.]+\s*GHz)", cell)
                freq = freq_m.group(1) if freq_m else ""
                prev = by_ssid_iw.get(ssid)
                if prev is None or sig_pct > prev.signal_pct:
                    by_ssid_iw[ssid] = WifiNetwork(ssid=ssid, signal_pct=sig_pct, security=enc, freq=freq)
            nets = sorted(by_ssid_iw.values(), key=lambda n: (-n.signal_pct, n.ssid))
            return True, nets, f"Found {len(nets)} wireless network(s)"
        return False, [], f"Wi-Fi scan failed: {err or 'iwlist error'}"

    return False, [], "Neither nmcli nor iwlist found on system"


def connect_wifi(
    ssid: str, password: Optional[str] = None, collector: Optional[PiCollector] = None
) -> Tuple[bool, str]:
    """Connect the Pi to the given Wi-Fi SSID."""
    if not ssid:
        return False, "SSID cannot be empty"

    if collector and collector.demo:
        collector._demo_wifi_on = True
        collector._demo_wifi_ssid = ssid
        return True, f"[DEMO] Connected to '{ssid}'"

    if shutil.which("nmcli"):
        # Ensure Wi-Fi radio is enabled first
        _run(["nmcli", "radio", "wifi", "on"], timeout=3.0)
        cmd = ["nmcli", "dev", "wifi", "connect", ssid]
        if password:
            cmd.extend(["password", password])
        rc, out, err = _run(cmd, timeout=15.0)
        if rc != 0 and ("not authorized" in err.lower() or "permission" in err.lower()):
            rc, out, err = _run(["sudo", "-n"] + cmd, timeout=15.0)
        if rc == 0:
            return True, f"Connected to '{ssid}'"
        return False, f"Failed to connect to '{ssid}': {err or out or 'nmcli error'}"

    return False, "nmcli is required to connect to Wi-Fi networks"


# ---------------------------------------------------------------------------
# Native PiMon-inspired health checks (no SSH transport or external dependency)
# ---------------------------------------------------------------------------

@dataclass
class HealthCheck:
    key: str
    label: str
    status: str
    value: str
    note: str = ""
    numeric: Optional[float] = None


def finite(value: Optional[float]) -> bool:
    return value is not None and math.isfinite(value)


def health_band(value: Optional[float], warn: float, crit: float) -> str:
    if not finite(value):
        return "unknown"
    return "crit" if value >= crit else ("warn" if value >= warn else "ok")


def sample_state(snap: SystemSnapshot, stale_after: float = 10.0, now: Optional[float] = None) -> str:
    current = time.monotonic() if now is None else now
    if not finite(snap.sampled_at) or not finite(current):
        return "unknown"
    age = current - snap.sampled_at
    if snap.collection_error or age < 0 or age > stale_after:
        return "stale"
    return "fresh"


def evaluate_health(snap: SystemSnapshot, expected_mounts: Optional[List[str]] = None,
                    stale_after: float = 10.0, now: Optional[float] = None) -> Tuple[str, List[HealthCheck]]:
    """Evaluate read-only measurements. Unknown or old readings never yield OK."""
    current = time.monotonic() if now is None else now
    state = sample_state(snap, stale_after, current)
    age = max(0.0, current - snap.sampled_at) if finite(snap.sampled_at) and finite(current) else None
    checks = [HealthCheck("data", "Data", "ok" if state == "fresh" else "unknown",
                          f"{state.upper()}" + (f" ({age:.1f}s old)" if age is not None else ""),
                          ("last-known values, not current health" + ("; " + snap.collection_error if snap.collection_error else "")) if state == "stale" else snap.collection_error)]
    raw = snap.thermal.throttled_raw
    bits = None
    try:
        bits = int(raw, 16) if raw and re.fullmatch(r"0x[0-9a-fA-F]+", raw) else None
    except ValueError:
        pass
    labels = ["under-voltage", "frequency capped", "throttled", "soft temperature limit"]
    active = [name for i, name in enumerate(labels) if bits is not None and bits & (1 << i)]
    sticky = [name for i, name in enumerate(labels) if bits is not None and bits & (1 << (i + 16))]
    unknown_bits = bits & ~0xF000F if bits is not None else 0
    note_parts = []
    if active:
        note_parts.append("NOW: " + ", ".join(active))
    if sticky:
        note_parts.append("SINCE BOOT: " + ", ".join(sticky))
    if unknown_bits:
        note_parts.append(f"unrecognized bits {unknown_bits:#x}")
    throttle_status = "unknown" if bits is None else "crit" if active else "warn" if sticky or unknown_bits else "ok"
    checks.append(HealthCheck("throttle", "Throttle", throttle_status, raw or "N/A",
                              "; ".join(note_parts) or ("clean since boot" if bits == 0 else "unavailable")))
    temp = snap.thermal.cpu_temp_c
    checks.append(HealthCheck("temp", "SoC temp", health_band(temp, 70, 80), f"{temp:.1f} C" if finite(temp) else "N/A", numeric=temp))
    load = snap.cpu.load_avg[0] if snap.cpu.load_known and snap.cpu.core_count > 0 else None
    per_core = load / snap.cpu.core_count if finite(load) else None
    checks.append(HealthCheck("load", "Load/core", health_band(per_core, .75, 1.5),
                              f"{per_core:.2f} ({snap.cpu.core_count} cores)" if finite(per_core) else "N/A", numeric=per_core))
    volts = snap.thermal.core_volts
    vs = "unknown" if not finite(volts) or not finite(per_core) else (
        "crit" if per_core > .25 and volts <= .80 else "warn" if per_core > .25 and volts <= .85 else "ok")
    checks.append(HealthCheck("volts", "Core volts", vs, f"{volts:.3f} V" if finite(volts) else "N/A",
                              "load-gated threshold; throttle bits are the primary power warning", volts))
    mem = snap.mem
    mem_pct = 100 * mem.used_mb / mem.total_mb if mem.memory_known and finite(mem.total_mb) and finite(mem.used_mb) and mem.total_mb > 0 and mem.used_mb >= 0 else None
    checks.append(HealthCheck("mem", "Memory", health_band(mem_pct, 85, 95),
                              f"{mem_pct:.1f}%" if finite(mem_pct) else "N/A", numeric=mem_pct))
    swap_known = mem.swap_known and finite(mem.swap_used_mb) and finite(mem.swap_total_mb) and 0 <= mem.swap_used_mb <= mem.swap_total_mb
    checks.append(HealthCheck("swap", "Swap used", "unknown" if not swap_known else "warn" if mem.swap_used_mb > 0 else "ok",
                              f"{mem.swap_used_mb:.1f} MiB" if swap_known else "N/A"))
    mounts = {mount.mountpoint: mount for mount in snap.mounts}
    for path in dict.fromkeys(list(mounts) + list(expected_mounts or ["/"])):
        mount = mounts.get(path)
        pct = mount.pct if mount and mount.usage_known and finite(mount.total_gb) and mount.total_gb > 0 and finite(mount.pct) and 0 <= mount.pct <= 100 else None
        checks.append(HealthCheck("disk:" + path, path, health_band(pct, 80, 90),
                                  f"{pct:.1f}% used" if finite(pct) else "not mounted / not reported",
                                  "capacity only; not SMART or remaining drive life", pct))
    statuses = {item.status for item in checks}
    worst = "crit" if "crit" in statuses else "warn" if "warn" in statuses else "unknown" if "unknown" in statuses else "ok"
    # Historical critical readings are not a fresh critical verdict.
    if state != "fresh":
        worst = "stale" if state == "stale" else "unknown"
    return worst, checks


class HealthHistory:
    """60 session-only samples. None denotes a gap, never an invented zero."""
    def __init__(self, limit: int = 60) -> None:
        self.values = {key: deque(maxlen=limit) for key in ("temp", "load", "mem", "disk:/")}

    def record(self, snap: SystemSnapshot, stale_after: float = 10.0) -> None:
        _, checks = evaluate_health(snap, stale_after=stale_after)
        by_key = {item.key: item for item in checks}
        fresh = sample_state(snap, stale_after) == "fresh"
        for key, values in self.values.items():
            value = by_key[key].numeric if key in by_key and fresh else None
            values.append(value if finite(value) else None)

    def lines(self, width: int = 30) -> List[str]:
        lines = []
        for key, values in self.values.items():
            data = list(values)[-max(1, width):]
            valid = [value for value in data if finite(value)]
            low, high = (min(valid), max(valid)) if valid else (0, 0)
            levels = ".:-=+*#%@"
            graph = "".join("?" if value is None else levels[4 if high == low else min(8, int((value-low)/(high-low)*8))] for value in data)
            span = f"{low:.1f}..{high:.1f}" if valid else "no readings"
            lines.append(f"{key}: {graph or '?'} [{span}]")
        return lines


def print_health(snap: SystemSnapshot, expected_mounts: Optional[List[str]] = None) -> int:
    worst, checks = evaluate_health(snap, expected_mounts)
    print(f"HEALTH: {worst.upper()} (native PiMon-style checks)")
    for item in checks:
        print(f"[{item.status.upper():7}] {item.label}: {item.value}" + (f" | {item.note}" if item.note else ""))
    return {"ok": 0, "warn": 1, "crit": 2, "unknown": 3, "stale": 3}[worst]


# ---------------------------------------------------------------------------
# Curses dashboard
# ---------------------------------------------------------------------------

class PiDashTUI:
    def __init__(self, collector: PiCollector, refresh_sec: float = 1.5,
                 expected_mounts: Optional[List[str]] = None) -> None:
        self.collector = collector
        self.refresh_sec = refresh_sec
        self.sort_by = "cpu"  # cpu | mem | pid
        self.scroll_offset = 0
        self.show_help = False
        self.show_details = False
        self.show_health = False
        self.health_offset = 0
        self.expected_mounts = expected_mounts or ["/"]
        self.health_history = HealthHistory()
        self.status_msg = ""
        self.status_until = 0.0

    def _set_status(self, msg: str, duration: float = 4.0) -> None:
        self.status_msg = msg
        self.status_until = time.monotonic() + duration

    def run(self, stdscr: curses.window) -> None:
        try:
            curses.curs_set(0)
        except curses.error:
            pass  # Some valid terminals cannot change cursor visibility.
        stdscr.nodelay(True)
        stdscr.timeout(100)
        self._init_colors()

        last_fetch = 0.0
        snap: Optional[SystemSnapshot] = None

        while True:
            now = time.monotonic()
            if snap is None or (now - last_fetch >= self.refresh_sec):
                try:
                    snap = self.collector.collect(sort_by=self.sort_by)
                except (OSError, ValueError, subprocess.SubprocessError) as exc:
                    # Preserve a last-known snapshot without calling it current.
                    snap = snap or SystemSnapshot()
                    snap.collection_error = f"Collection failed ({type(exc).__name__})"
                self.health_history.record(snap, stale_after=max(5.0, self.refresh_sec * 3))
                last_fetch = time.monotonic()
                self._draw(stdscr, snap)

            ch = stdscr.getch()
            if ch == -1:
                continue

            if self.show_help:
                self.show_help = False
                if snap:
                    self._draw(stdscr, snap)
                continue

            if self.show_health:
                if ch in (27, ord("p"), ord("P"), ord("q"), ord("Q"), ord("o"), ord("O"), ord("d"), ord("D")):
                    self.show_health = False
                    if ch in (ord("o"), ord("O"), ord("d"), ord("D")):
                        self.show_details = ch in (ord("d"), ord("D"))
                elif ch == curses.KEY_DOWN:
                    self.health_offset += 1
                elif ch == curses.KEY_UP:
                    self.health_offset = max(0, self.health_offset - 1)
                if snap:
                    self._draw(stdscr, snap)
                continue

            if ch in (ord("q"), ord("Q"), 27):  # q or Esc
                break
            elif ch in (ord("h"), ord("?")):
                self.show_help = True
                if snap:
                    self._draw(stdscr, snap)
            elif ch in (ord("p"), ord("P")):
                self.show_health = True
                self.health_offset = 0
                if snap:
                    self._draw(stdscr, snap)
            elif ch in (ord("r"), ord("R")):
                last_fetch = 0.0
            elif ch in (ord("b"), ord("B")):
                ok, msg = toggle_bluetooth("toggle", self.collector)
                self._set_status(msg)
                last_fetch = 0.0
            elif ch in (ord("d"), ord("D"), ord("o"), ord("O")):
                self.show_details = ch in (ord("d"), ord("D")) and not self.show_details
                if snap:
                    self._draw(stdscr, snap)
            elif ch in (ord("s"), ord("S")):
                self.show_details = True
                order = ["cpu", "mem", "pid"]
                self.sort_by = order[(order.index(self.sort_by) + 1) % len(order)]
                self.scroll_offset = 0
                self._set_status(f"Sorting processes by: {self.sort_by.upper()}")
                last_fetch = 0.0
            elif ch in (ord("+"), ord("=")):
                self.refresh_sec = max(0.5, round(self.refresh_sec - 0.5, 1))
                self._set_status(f"Refresh interval: {self.refresh_sec:.1f}s")
                if snap:
                    self._draw(stdscr, snap)
            elif ch in (ord("-"), ord("_")):
                self.refresh_sec = min(10.0, round(self.refresh_sec + 0.5, 1))
                self._set_status(f"Refresh interval: {self.refresh_sec:.1f}s")
                if snap:
                    self._draw(stdscr, snap)
            elif ch == curses.KEY_DOWN and self.show_details:
                self.scroll_offset += 1
                if snap:
                    self._draw(stdscr, snap)
            elif ch == curses.KEY_UP and self.show_details:
                self.scroll_offset = max(0, self.scroll_offset - 1)
                if snap:
                    self._draw(stdscr, snap)
            elif ch == curses.KEY_RESIZE:
                if snap:
                    self._draw(stdscr, snap)

    def _init_colors(self) -> None:
        if not curses.has_colors():
            return
        curses.start_color()
        try:
            curses.use_default_colors()
            bg = -1
        except curses.error:
            bg = curses.COLOR_BLACK
        curses.init_pair(1, curses.COLOR_CYAN, bg)     # Headers / Labels
        curses.init_pair(2, curses.COLOR_GREEN, bg)    # Healthy / Low
        curses.init_pair(3, curses.COLOR_YELLOW, bg)   # Warning / Medium
        curses.init_pair(4, curses.COLOR_RED, bg)      # Critical / High
        curses.init_pair(5, curses.COLOR_WHITE, curses.COLOR_BLUE)   # Top bar
        curses.init_pair(6, curses.COLOR_BLACK, curses.COLOR_CYAN)   # Footer keys
        curses.init_pair(7, curses.COLOR_MAGENTA, bg)  # Accent / USB

    def _c(self, pair_id: int) -> int:
        return curses.color_pair(pair_id) if curses.has_colors() else 0

    def _pct_color(self, pct: float) -> int:
        if pct >= 85.0:
            return self._c(4)
        if pct >= 60.0:
            return self._c(3)
        return self._c(2)

    def _temp_color(self, temp_c: Optional[float]) -> int:
        if temp_c is None:
            return 0
        if temp_c >= 75.0:
            return self._c(4)
        if temp_c >= 60.0:
            return self._c(3)
        return self._c(2)

    def _safe_add(self, win: curses.window, y: int, x: int, text: str, attr: int = 0) -> None:
        h, w = win.getmaxyx()
        if y < 0 or y >= h or x < 0 or x >= w:
            return
        avail = w - x - 1
        if avail <= 0:
            return
        try:
            win.addnstr(y, x, text, avail, attr)
        except curses.error:
            pass

    def _draw_bar(
        self, win: curses.window, y: int, x: int, width: int, pct: float, suffix: str = ""
    ) -> None:
        bar_w = max(8, width - len(suffix) - 3)
        filled = int(round(max(0.0, min(100.0, pct)) / 100.0 * bar_w))
        empty = bar_w - filled
        self._safe_add(win, y, x, "[", curses.A_BOLD)
        self._safe_add(win, y, x + 1, "|" * filled, self._pct_color(pct) | curses.A_BOLD)
        self._safe_add(win, y, x + 1 + filled, " " * empty, curses.A_DIM)
        self._safe_add(win, y, x + 1 + bar_w, f"] {suffix}", curses.A_BOLD)

    def _draw(self, win: curses.window, snap: SystemSnapshot) -> None:
        win.erase()
        h, w = win.getmaxyx()
        if h < 12 or w < 50:
            self._safe_add(win, 0, 0, f"Terminal too small ({w}x{h}). Resize to >= 50x12.")
            win.refresh()
            return

        if self.show_health:
            self._draw_health(win, snap, h, w)
            return
        if not self.show_details:
            self._draw_overview(win, snap, h, w)
            if self.show_help:
                self._draw_help_modal(win, h, w)
            win.refresh()
            return

        # Compact terminals get a single-column summary instead of overlapping bars.
        if w < 100 or h < 24:
            self._draw_compact(win, snap, h, w)
            return

        # --- Top Header Bar ---
        title = f" DETAILS{' [DEMO]' if self.collector.demo else ''}{' [LAST-KNOWN]' if sample_state(snap, max(5.0, self.refresh_sec * 3)) != 'fresh' else ''} | {snap.hostname} | {snap.model}"
        right = f"Uptime: {snap.uptime_str} "
        header_line = title.ljust(max(0, w - len(right) - 1)) + right
        self._safe_add(win, 0, 0, header_line[: w - 1], self._c(5) | curses.A_BOLD)

        sub_line = (
            f" OS: {snap.os_name} | Kernel: {snap.kernel} | "
            f"Load: {snap.cpu.load_avg[0]:.2f} {snap.cpu.load_avg[1]:.2f} {snap.cpu.load_avg[2]:.2f}"
        )
        if snap.ssh_client_ip:
            sub_line += f" | SSH from: {snap.ssh_client_ip}"
        self._safe_add(win, 1, 0, sub_line, curses.A_DIM)

        y = 3
        half_w = w // 2

        # --- Left Column: CPU & Memory ---
        self._safe_add(win, y, 1, f"CPU ({snap.cpu.overall_pct:4.1f}%)", self._c(1) | curses.A_BOLD)
        temp_str = f"{snap.thermal.cpu_temp_c:.1f}C" if snap.thermal.cpu_temp_c is not None else "N/A"
        freq_str = f"{snap.cpu.freq_mhz:.0f}MHz" if snap.cpu.freq_mhz else ""
        self._safe_add(
            win,
            y,
            15,
            f"Temp: {temp_str} {freq_str}",
            self._temp_color(snap.thermal.cpu_temp_c) | curses.A_BOLD,
        )
        y += 1

        if snap.thermal.throttled_flags:
            flags = ", ".join(snap.thermal.throttled_flags)
            self._safe_add(win, y, 1, f"! {flags}", self._c(4) | curses.A_BOLD)
            y += 1

        cores = snap.cpu.per_core_pct or [snap.cpu.overall_pct]
        for idx, cpct in enumerate(cores[:8]):
            self._safe_add(win, y, 1, f"CPU{idx}", self._c(1))
            self._draw_bar(win, y, 6, half_w - 8, cpct, f"{cpct:5.1f}%")
            y += 1

        # Memory & Swap
        mem = snap.mem
        mem_pct = (mem.used_mb / mem.total_mb * 100.0) if mem.total_mb > 0 else 0.0
        self._safe_add(win, y, 1, "MEM ", self._c(1) | curses.A_BOLD)
        mem_lbl = f"{mem.used_mb/1024:.2f}/{mem.total_mb/1024:.2f}G ({mem_pct:4.1f}%)"
        self._draw_bar(win, y, 6, half_w - 8, mem_pct, mem_lbl)
        y += 1

        swap_pct = (mem.swap_used_mb / mem.swap_total_mb * 100.0) if mem.swap_total_mb > 0 else 0.0
        self._safe_add(win, y, 1, "SWP ", self._c(1))
        swp_lbl = f"{mem.swap_used_mb:.0f}/{mem.swap_total_mb:.0f}M ({swap_pct:4.1f}%)"
        self._draw_bar(win, y, 6, half_w - 8, swap_pct, swp_lbl)
        y += 1

        left_end_y = y

        # --- Right Column: Network, Wi-Fi, Bluetooth ---
        ry = 3
        rx = half_w + 1
        rw = w - rx - 1
        self._safe_add(win, ry, rx, "CONNECTIVITY & RADIOS", self._c(1) | curses.A_BOLD)
        ry += 1

        wf_txt, signal, wf_attr = self._wifi_status(snap.wifi)
        self._safe_add(win, ry, rx, (wf_txt + (" | " + signal if signal else ""))[:rw], wf_attr | curses.A_BOLD)
        ry += 1

        # Bluetooth line
        bt = snap.bluetooth
        if bt.enabled is False or bt.powered is False:
            bt_txt = "Bluetooth: OFF"
            bt_attr = self._c(4)
        elif bt.enabled or bt.powered:
            devs = f" [{', '.join(bt.connected_devices)}]" if bt.connected_devices else " [no devices]"
            bt_txt = f"Bluetooth: ON{devs}"
            bt_attr = self._c(2)
        else:
            bt_txt = "Bluetooth: N/A"
            bt_attr = curses.A_DIM
        self._safe_add(win, ry, rx, bt_txt, bt_attr | curses.A_BOLD)
        ry += 1

        # Interfaces
        for iface in snap.interfaces[:4]:
            state = "UP" if iface.is_up else "DN"
            col = self._c(2) if iface.is_up else curses.A_DIM
            ip_s = iface.ip4 or "-"
            line = f"{iface.name:<6} {state} {ip_s:<18} RX:{iface.rx_kbps:6.1f} TX:{iface.tx_kbps:6.1f} KB/s"
            if len(line) > rw:
                self._safe_add(win, ry, rx, f"{iface.name} {state} {ip_s}"[:rw], col)
                ry += 1
                line = f" RX:{iface.rx_kbps:6.1f} TX:{iface.tx_kbps:6.1f} KB/s"
            self._safe_add(win, ry, rx, line[:rw], col)
            ry += 1

        y = max(left_end_y, ry) + 1

        # --- Storage & USB Drives ---
        self._safe_add(win, y, 1, "STORAGE & USB DRIVES", self._c(1) | curses.A_BOLD)
        y += 1
        for m in snap.mounts[:6]:
            tag = m.transport.upper() if m.transport else "DSK"
            tag_attr = self._c(7) | curses.A_BOLD if tag == "USB" else self._c(1)
            self._safe_add(win, y, 1, f"[{tag:<4}]", tag_attr)
            lbl = f"{m.mountpoint}"
            if m.label:
                lbl += f" ({m.label})"
            info = f"{m.used_gb:5.1f}/{m.total_gb:5.1f}G ({m.pct:4.1f}%)"
            self._safe_add(win, y, 8, lbl[: max(10, half_w - 10)], 0)
            bar_x = max(28, half_w - 6)
            if w - bar_x > 26:
                self._draw_bar(win, y, bar_x, w - bar_x - 2, m.pct, info)
            else:
                self._safe_add(win, y, w - len(info) - 2, info, self._pct_color(m.pct))
            y += 1

        if snap.usb_devices:
            usb_names = ", ".join(d.name for d in snap.usb_devices[:4])
            if len(snap.usb_devices) > 4:
                usb_names += f" (+{len(snap.usb_devices) - 4} more)"
            self._safe_add(win, y, 1, f"USB Bus: {usb_names}", self._c(7))
            y += 1

        y += 1

        # --- Process Table (htop-style) ---
        if y < h - 3:
            hdr = f" {'PID':>6}  {'USER':<10} {'CPU%':>6} {'MEM%':>6}  COMMAND (sort: {self.sort_by.upper()})"
            self._safe_add(win, y, 0, hdr.ljust(w - 1), self._c(6) | curses.A_BOLD)
            y += 1

            avail_rows = max(0, h - 2 - y)
            self.scroll_offset = min(self.scroll_offset, max(0, len(snap.processes) - avail_rows))
            procs = snap.processes[self.scroll_offset : self.scroll_offset + avail_rows]
            for p in procs:
                line = f" {p.pid:>6}  {p.user:<10.10} {p.cpu_pct:6.1f} {p.mem_pct:6.1f}  {p.command}"
                self._safe_add(win, y, 0, line, 0)
                y += 1

        self._draw_status(win, h)
        footer_items = [
            ("o", "Overview"),
            ("p", "Health"),
            ("b", "BT"),
            ("s", f"Sort:{self.sort_by.upper()}"),
            ("+/-", f"{self.refresh_sec:.1f}s"),
            ("r", "Refresh"),
            ("?", "Help"),
            ("q", "Quit"),
        ]
        fx = 0
        for key, label in footer_items:
            if fx >= w - 2:
                break
            self._safe_add(win, h - 1, fx, f" {key} ", self._c(6) | curses.A_BOLD)
            fx += len(key) + 2
            self._safe_add(win, h - 1, fx, f"{label} ", 0)
            fx += len(label) + 1

        if self.show_help:
            self._draw_help_modal(win, h, w)

        win.refresh()

    def _draw_compact(self, win: curses.window, snap: SystemSnapshot, h: int, w: int) -> None:
        """Readable summary/process viewport down to the documented 50x12 minimum."""
        title = f" DETAILS{' [DEMO]' if self.collector.demo else ''}{' [LAST-KNOWN]' if sample_state(snap, max(5.0, self.refresh_sec * 3)) != 'fresh' else ''} | {snap.hostname} | {snap.uptime_str}"
        self._safe_add(win, 0, 0, title, self._c(5) | curses.A_BOLD)
        temp = f"{snap.thermal.cpu_temp_c:.1f}C" if snap.thermal.cpu_temp_c is not None else "N/A"
        self._safe_add(win, 1, 0, f" CPU {snap.cpu.overall_pct:.1f}% | Temp {temp} | Load {snap.cpu.load_avg[0]:.2f}")
        self._safe_add(win, 2, 0, f" RAM {snap.mem.used_mb/1024:.2f}/{snap.mem.total_mb/1024:.2f}G | Swap {snap.mem.swap_used_mb:.0f}/{snap.mem.swap_total_mb:.0f}M")
        wifi, signal, _ = self._wifi_status(snap.wifi)
        self._safe_add(win, 3, 0, " " + (signal + " | " if signal else "") + wifi)
        y = 4
        # Reserve header + at least two rows for processes, status, and footer.
        budget = max(0, h - 9)
        details = []
        if snap.thermal.throttled_flags:
            details.append(" ! " + ", ".join(snap.thermal.throttled_flags))
        details += [f" {i.name} {'UP' if i.is_up else 'DN'} {i.ip4 or '-'} RX {i.rx_kbps:.1f} TX {i.tx_kbps:.1f} KB/s" for i in snap.interfaces]
        details += [f" [{(m.transport or 'disk').upper()}] {m.mountpoint} {m.used_gb:.1f}/{m.total_gb:.1f}G {m.pct:.0f}%" for m in snap.mounts]
        details += [f" USB: {d.name}" for d in snap.usb_devices]
        if len(details) > budget and budget:
            details = details[:budget - 1] + [" More detail: enlarge terminal or run pidash status"]
        for line in details[:budget]:
            self._safe_add(win, y, 0, line)
            y += 1
        self._safe_add(win, y, 0, f"    PID  CPU%  MEM% COMMAND ({self.sort_by.upper()})", self._c(6) | curses.A_BOLD)
        y += 1
        rows = max(0, h - 2 - y)
        self.scroll_offset = min(self.scroll_offset, max(0, len(snap.processes) - rows))
        for proc in snap.processes[self.scroll_offset:self.scroll_offset + rows]:
            self._safe_add(win, y, 0, f" {proc.pid:6} {proc.cpu_pct:5.1f} {proc.mem_pct:5.1f} {proc.command}")
            y += 1
        self._draw_status(win, h)
        self._safe_add(win, h-1, 0, " o Overview | p Health | ? Help | q Quit", self._c(6))
        if self.show_help:
            self._draw_help_modal(win, h, w)
        win.refresh()

    @staticmethod
    def _display_text(label: str) -> str:
        """Never send control characters from network or OS labels to curses."""
        return "".join(ch if ch.isprintable() else "?" for ch in label)

    def _bounded(self, text: str, cells: int) -> str:
        """Fit display cells, not just code points (SSID/path may have CJK text)."""
        text = self._display_text(text)
        def width(ch: str) -> int:
            return 0 if unicodedata.combining(ch) else 2 if unicodedata.east_asian_width(ch) in ("W", "F") else 1
        if sum(width(ch) for ch in text) <= cells:
            return text
        out = ""
        remaining = max(0, cells - 1)
        for ch in text:
            size = width(ch)
            if size > remaining:
                break
            out += ch
            remaining -= size
        return out + "~" if cells > 0 else ""

    def _wifi_status(self, wifi: WifiStatus) -> Tuple[str, str, int]:
        if wifi.enabled is False:
            return "Wi-Fi Off", "", curses.A_DIM
        if wifi.connected:
            label = self._display_text(wifi.ssid) if wifi.ssid else "Connected (SSID unavailable)"
            if wifi.signal_pct is not None and 0 <= wifi.signal_pct <= 100:
                signal = f"Signal {wifi.signal_pct}%"
            elif wifi.signal_dbm is not None and -120 <= wifi.signal_dbm < 0:
                signal = f"Signal {wifi.signal_dbm} dBm"
            else:
                signal = "Signal unavailable"
            return label, signal, 0
        if wifi.enabled:
            return "Wi-Fi Disconnected", "", self._c(3)
        return "Wi-Fi Unknown", "", curses.A_DIM

    def _draw_status(self, win: curses.window, h: int) -> None:
        if self.status_msg and time.monotonic() < self.status_until:
            self._safe_add(win, h - 2, 1, self.status_msg, self._c(3) | curses.A_BOLD)

    def _draw_overview(self, win: curses.window, snap: SystemSnapshot, h: int, w: int) -> None:
        dim = curses.A_DIM
        accent = self._c(1) | curses.A_BOLD
        strong = curses.A_BOLD
        freshness = max(5.0, self.refresh_sec * 3)
        severity, checks = evaluate_health(snap, self.expected_mounts, freshness)
        values = {item.key: item for item in checks}
        levels = {"ok": ("OK", self._c(2)), "warn": ("ATTENTION", self._c(3)),
                  "crit": ("CRITICAL", self._c(4)), "unknown": ("UNKNOWN", self._c(3)),
                  "stale": ("LAST-KNOWN", self._c(3))}
        badge, badge_color = levels[severity]
        header = "PI DASHBOARD" + (" [DEMO]" if self.collector.demo else "")
        self._safe_add(win, 0, 1, header, accent)
        self._safe_add(win, 0, w - len(badge) - 2, badge, badge_color | strong)
        meta = "  /  ".join(part for part in (snap.hostname, snap.model, "Up " + snap.uptime_str if snap.uptime_str else "") if part)
        self._safe_add(win, 1, 1, self._bounded(meta, w - 3), dim)

        # Lead with three comparable measurements; no process rows compete with them.
        span = (w - 2) // 3
        cpu = f"{snap.cpu.overall_pct:.1f}%" if snap.cpu.per_core_pct and finite(snap.cpu.overall_pct) else "N/A"
        prominent = [("TEMPERATURE", values["temp"].value),
                     ("CPU USAGE", cpu), ("MEMORY", values["mem"].value)]
        for i, (label, value) in enumerate(prominent):
            x = 1 + i * span
            self._safe_add(win, 3, x, label, accent)
            self._safe_add(win, 4, x, value, strong)
        if h >= 15:
            notes = ("SoC", values["load"].value + " load/core",
                     f"{snap.mem.used_mb/1024:.1f} / {snap.mem.total_mb/1024:.1f} GiB" if values["mem"].status != "unknown" else "Reading unavailable")
            for i, note in enumerate(notes):
                self._safe_add(win, 5, 1 + i * span, self._bounded(note, span - 2), dim)

        wifi, signal, wifi_attr = self._wifi_status(snap.wifi)
        split = w >= 78
        left = 1
        right = w // 2 + 2 if split else 1
        row = 7 if h >= 15 else 6
        self._safe_add(win, row, left, "WI-FI", accent)
        if signal:
            signal_x = right - len(signal) - 3 if split else w - len(signal) - 2
            self._safe_add(win, row, signal_x, signal, strong if signal != "Signal unavailable" else dim)
        wifi_width = right - 4 if split else w - 3
        self._safe_add(win, row + 1, left, self._bounded(wifi, wifi_width), wifi_attr | strong)
        if h >= 15 and row + 2 < h - 2:
            bt = radio_label(bluetooth_state(snap.bluetooth))
            self._safe_add(win, row + 2, left, f"Bluetooth {bt}", dim)

        storage_row = row if split else row + (3 if h >= 15 else 2)
        if storage_row < h - 2:
            self._safe_add(win, storage_row, right, "STORAGE", accent)
        mounts = sorted(snap.mounts, key=lambda m: (m.mountpoint != "/", m.mountpoint == "/boot/firmware", m.mountpoint))
        slots = min(5, max(0, h - storage_row - 3))
        if not mounts and slots:
            self._safe_add(win, storage_row + 1, right, "No mount data", dim)
        for index, m in enumerate(mounts[:slots], 1):
            usage = values.get("disk:" + m.mountpoint)
            caption = "System /" if m.mountpoint == "/" else m.mountpoint
            val = usage.value if usage and usage.numeric is not None else "N/A"
            val_x = w - len(val) - 2
            self._safe_add(win, storage_row + index, right, self._bounded(caption, val_x - right - 2))
            self._safe_add(win, storage_row + index, val_x, val, strong)

        if severity == "stale" and h >= 15 and not self.status_msg:
            self._safe_add(win, h - 2, 1, "Last-known values; live readings unavailable.", self._c(3))
        self._draw_status(win, h)
        self._safe_add(win, h - 1, 0, " p Health   d Details   ? Help   q Quit ", self._c(6) | strong)

    def _draw_health(self, win: curses.window, snap: SystemSnapshot, h: int, w: int) -> None:
        worst, checks = evaluate_health(snap, self.expected_mounts, max(5.0, self.refresh_sec * 3))
        demo = " [DEMO]" if self.collector.demo else ""
        status_colors = {"ok": self._c(2), "warn": self._c(3), "crit": self._c(4), "unknown": self._c(3), "stale": self._c(3)}
        self._safe_add(win, 0, 1, f"PiMon Health{demo} | {worst.upper()}", status_colors[worst] | curses.A_BOLD)
        split = w >= 96 and h >= 16
        detail_w = w * 57 // 100 if split else w - 2
        lines: List[Tuple[str, str, int]] = []
        for item in checks:
            lines.append((item.status.upper(), f"{item.label}: {item.value}", status_colors[item.status]))
            if item.note and not item.key.startswith("disk:"):
                lines.extend(("", "   " + line, curses.A_DIM)
                             for line in textwrap.wrap(item.note, max(12, detail_w - 5)))
        if any(item.key.startswith("disk:") for item in checks):
            lines.append(("", " Storage: capacity only, not drive health.", curses.A_DIM))
        trends_w = w - detail_w - 3 if split else w - 2
        trend_lines = [("SESSION TRENDS", self._c(1) | curses.A_BOLD),
                       ("60 samples max; ? = missed reading", curses.A_DIM)]
        trend_lines.extend((line, 0) for line in self.health_history.lines(max(4, trends_w - 20)))
        if split:
            for i, (line, attr) in enumerate(trend_lines, 2):
                self._safe_add(win, i, detail_w + 2, self._bounded(line, trends_w), attr)
        else:
            lines.append(("", "", 0))
            lines.extend(("", line, attr) for line, attr in trend_lines)
        rows = max(1, h - 3)
        self.health_offset = min(self.health_offset, max(0, len(lines) - rows))
        for index, (badge, line, attr) in enumerate(lines[self.health_offset:self.health_offset + rows], 2):
            if badge:
                self._safe_add(win, index, 1, badge, attr | curses.A_BOLD)
                self._safe_add(win, index, 9, self._bounded(line, detail_w - 9))
            else:
                self._safe_add(win, index, 1, self._bounded(line, detail_w - 1), attr)
        footer = " p/Esc Back   Up/Down Scroll "
        if len(lines) > rows and w >= 65:
            footer += f"  {self.health_offset + 1}-{min(len(lines), self.health_offset + rows)}/{len(lines)} "
        self._safe_add(win, h-1, 0, footer, self._c(6))
        win.refresh()

    def _draw_help_modal(self, win: curses.window, h: int, w: int) -> None:
        lines = [
            " pidash Keyboard Shortcuts ",
            "",
            "  o       Overview",
            "  p       Health checks & session trends",
            "  d       Details (network, storage, processes)",
            "  s       Details and sort (CPU / MEM / PID)",
            "  b       Toggle Bluetooth ON/OFF",
            "  Wi-Fi    Status only; no network controls",
            "  Up/Down Scroll process list",
            "  + / -   Faster / slower refresh rate",
            "  r       Force immediate refresh",
            "  q / Esc Quit",
            "",
            " Press any key to close ",
        ]
        mw = min(w - 4, max(len(l) for l in lines) + 4)
        mh = min(h - 2, len(lines) + 2)
        sy = max(1, (h - mh) // 2)
        sx = max(2, (w - mw) // 2)
        for i in range(mh):
            self._safe_add(win, sy + i, sx, " " * mw, self._c(5))
        if mh < len(lines) + 2:
            lines = [
                " pidash Help (compact)",
                " o Overview | p Health | d Details",
                " s Sort | Up/Down Scroll | b Bluetooth",
                " r Refresh | +/- Rate | q/Esc Quit",
                " Wi-Fi is display-only.",
            ]
        for idx, line in enumerate(lines[: mh - 3]):
            attr = self._c(5) | (curses.A_BOLD if idx == 0 else 0)
            self._safe_add(win, sy + 1 + idx, sx + 2, line[:mw-4], attr)
        self._safe_add(win, sy + mh - 2, sx + 2, " Press any key to close"[:mw-4], self._c(5))


# ---------------------------------------------------------------------------
# CLI One-Shot Printers
# ---------------------------------------------------------------------------

def radio_label(enabled: Optional[bool]) -> str:
    return "ON" if enabled is True else ("OFF" if enabled is False else "N/A")


def bluetooth_state(bt: BluetoothStatus) -> Optional[bool]:
    if bt.enabled is False or bt.powered is False:
        return False
    return True if bt.enabled is True or bt.powered is True else None


def print_status(snap: SystemSnapshot) -> None:
    print(f"=== {snap.hostname} | {snap.model} ===")
    print(f"OS      : {snap.os_name} ({snap.kernel})")
    print(f"Uptime  : {snap.uptime_str} | Load: {snap.cpu.load_avg[0]:.2f}, {snap.cpu.load_avg[1]:.2f}, {snap.cpu.load_avg[2]:.2f}")
    temp = f"{snap.thermal.cpu_temp_c:.1f}°C" if snap.thermal.cpu_temp_c is not None else "N/A"
    freq = f" @ {snap.cpu.freq_mhz:.0f} MHz" if snap.cpu.freq_mhz else ""
    print(f"CPU     : {snap.cpu.overall_pct:.1f}%{freq} | Temp: {temp}")
    mem = snap.mem
    mem_pct = (mem.used_mb / mem.total_mb * 100.0) if mem.total_mb else 0.0
    print(f"Memory  : {mem.used_mb/1024:.2f} / {mem.total_mb/1024:.2f} GB ({mem_pct:.1f}%)")
    wf = snap.wifi
    signal = f", {wf.signal_pct}%" if wf.signal_pct is not None else ""
    wf_state = f"ON ({wf.ssid}{signal})" if wf.connected else ("ON (disconnected)" if wf.enabled is True else radio_label(wf.enabled))
    print(f"Wi-Fi   : {wf_state}")
    bt = snap.bluetooth
    bt_state = radio_label(bluetooth_state(bt))
    if bt.connected_devices:
        bt_state += f" (Connected: {', '.join(bt.connected_devices)})"
    print(f"BT      : {bt_state}")
    print("Storage :")
    for m in snap.mounts:
        tag = (m.transport or "disk").upper()
        print(f"  [{tag:<4}] {m.mountpoint:<16} {m.used_gb:5.1f}/{m.total_gb:5.1f} GB ({m.pct:4.1f}%) {m.device}")
    if snap.usb_devices:
        print("USB Bus :")
        for d in snap.usb_devices:
            print(f"  Bus {d.bus} Dev {d.device} [{d.usb_id}] {d.name}")


# ---------------------------------------------------------------------------
# Entrypoint
# ---------------------------------------------------------------------------

def refresh_interval(value: str) -> float:
    try:
        interval = float(value)
    except ValueError:
        raise argparse.ArgumentTypeError("refresh must be a number from 0.5 to 10 seconds")
    if not math.isfinite(interval) or not 0.5 <= interval <= 10:
        raise argparse.ArgumentTypeError("refresh must be a finite number from 0.5 to 10 seconds")
    return interval


def main(argv: Optional[List[str]] = None) -> int:
    parser = argparse.ArgumentParser(
        prog="pidash",
        description="Raspberry Pi overview, health dashboard, and command-line tools.",
    )
    parser.add_argument("--demo", action="store_true", help="Run with simulated Pi 4B 8GB data")
    parser.add_argument("-r", "--refresh", type=refresh_interval, default=1.5, help="Refresh interval: 0.5–10 seconds (default: 1.5)")

    sub = parser.add_subparsers(dest="cmd")
    parser.add_argument("--expect-mount", action="append", default=[], metavar="PATH",
                        help="Expected mount to include in health checks (repeatable, default /)")
    sub.add_parser("health", help="PiMon-style health checks (exit 0 OK, 1 warn, 2 critical, 3 unknown/stale)")
    sub.add_parser("status", help="Print a one-shot system summary and exit")
    sub.add_parser("usb", help="List mounted storage and connected USB devices")

    bt_p = sub.add_parser("bt", help="Control or inspect Bluetooth")
    bt_p.add_argument("action", choices=["on", "off", "toggle", "status"], default="status", nargs="?")

    wf_p = sub.add_parser("wifi", help="Control, scan, or connect Wi-Fi")
    wf_p.add_argument("action", choices=["on", "off", "toggle", "status", "scan", "connect"], default="status", nargs="?")
    wf_p.add_argument("ssid", nargs="?", help="SSID to connect to (when action is 'connect')")
    wf_p.add_argument("-p", "--password", default=None, help="Wi-Fi password (for 'connect')")
    wf_p.add_argument("--open", action="store_true", help="Connect without password prompt (open or saved network)")

    args = parser.parse_args(argv)
    if any(not path.startswith("/") for path in args.expect_mount):
        parser.error("--expect-mount requires an absolute mount path")
    collector = PiCollector(demo=args.demo)
    if not args.demo and sys.platform != "linux":
        print("Live collection requires Linux/Raspberry Pi OS. Use --demo on this computer.", file=sys.stderr)
        return 2
    if args.demo and args.cmd:
        print("[DEMO] Simulated data; no hardware or network actions.")

    if args.cmd == "health":
        try:
            snap = collector.collect()
        except (OSError, ValueError, subprocess.SubprocessError) as exc:
            snap = SystemSnapshot(collection_error=f"Collection failed ({type(exc).__name__})")
        return print_health(snap, args.expect_mount or ["/"])

    if args.cmd == "status":
        # Take two quick CPU samples 0.2s apart so CPU% is non-zero
        collector.collect()
        time.sleep(0.2)
        print_status(collector.collect())
        return 0

    if args.cmd == "usb":
        snap = collector.collect()
        print("Mounted Filesystems:")
        for m in snap.mounts:
            tag = (m.transport or "disk").upper()
            print(f"  [{tag:<4}] {m.device:<16} -> {m.mountpoint:<16} {m.used_gb:5.1f}/{m.total_gb:5.1f} GB ({m.pct:4.1f}%)")
        print("\nUSB Bus Devices:")
        for d in snap.usb_devices:
            print(f"  Bus {d.bus} Dev {d.device} [{d.usb_id}] {d.name}")
        return 0

    if args.cmd == "bt":
        if args.action == "status":
            snap = collector.collect()
            bt = snap.bluetooth
            print("Bluetooth:", radio_label(bluetooth_state(bt)))
            if bt.connected_devices:
                print("Connected:", ", ".join(bt.connected_devices))
            return 0
        ok, msg = toggle_bluetooth(args.action, collector)
        print(msg)
        return 0 if ok else 1

    if args.cmd == "wifi":
        if args.action == "status":
            snap = collector.collect()
            wf = snap.wifi
            sig = f" ({wf.signal_pct}%)" if wf.signal_pct is not None else ""
            print("Wi-Fi:", radio_label(wf.enabled), f"| SSID: {wf.ssid or 'none'}{sig}")
            return 0
        if args.action == "scan":
            ok, nets, msg = scan_wifi_networks(collector, rescan=True)
            if not ok:
                print(msg)
                return 1
            print(f"{'':2} {'SSID':<28} {'SIGNAL':>6}  {'SECURITY':<14} {'FREQ'}")
            for n in nets:
                mark = "*" if n.in_use else " "
                print(f"{mark}  {n.ssid:<28.28} {n.signal_pct:>5}%  {n.security:<14.14} {n.freq}")
            return 0
        if args.action == "connect":
            if not args.ssid:
                print("Usage: pidash wifi connect <SSID> [-p PASSWORD | --open]")
                return 1
            pw = args.password
            if pw is None and not args.open and sys.stdin.isatty():
                pw = getpass.getpass(f"Password for '{args.ssid}' (leave blank if open/saved): ") or None
            ok, msg = connect_wifi(args.ssid, pw, collector)
            print(msg)
            return 0 if ok else 1
        ok, msg = toggle_wifi(args.action, collector)
        print(msg)
        return 0 if ok else 1

    # Interactive curses TUI
    if not sys.stdin.isatty() or not sys.stdout.isatty():
        print("Interactive dashboard needs a terminal. Use 'pidash status' (or '--demo status') for text output.", file=sys.stderr)
        return 2
    tui = PiDashTUI(collector=collector, refresh_sec=args.refresh, expected_mounts=args.expect_mount)
    try:
        curses.wrapper(tui.run)
    except KeyboardInterrupt:
        pass
    except curses.error as exc:
        print(f"Cannot initialize terminal: {exc}. Check TERM or use 'pidash status'.", file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
