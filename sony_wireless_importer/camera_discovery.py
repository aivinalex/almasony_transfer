"""Camera discovery: probe the current network, scan the LAN, and list Sony
camera access points broadcast in Wi-Fi scan results."""

from __future__ import annotations

import logging
import re
import shutil
import socket
import subprocess
import time
from concurrent.futures import ThreadPoolExecutor, as_completed
from dataclasses import dataclass, field
from typing import Callable, List, Optional, Sequence, Tuple

from . import camera_registry, sony_protocol

log = logging.getLogger(__name__)

CAMERA_PORT = sony_protocol.DEFAULT_PORT
CAMERA_AP_IP = sony_protocol.DEFAULT_IP  # classic "Send to Smartphone" address


@dataclass
class Candidate:
    host: str
    port: int = CAMERA_PORT
    source: str = "current-network"  # current-network | camera-wifi | manual
    ssid: str = ""
    model_id: str = ""
    model_name: str = ""
    manufacturer: str = ""
    online: bool = False
    detail: str = ""
    device: Optional[object] = field(default=None, repr=False)  # DeviceInfo

    def label(self) -> str:
        if self.online and self.host:
            name = self.model_name or self.model_id or "Camera"
            return f"{name} — {self.host}:{self.port} ({self.source})"
        if self.ssid:
            name = self.model_name or self.model_id or "Sony camera"
            return f"{name} — Wi-Fi '{self.ssid}' (not connected yet)"
        return f"{self.host}:{self.port}"

    def to_dict(self) -> dict:
        return {
            "host": self.host, "port": self.port, "source": self.source,
            "ssid": self.ssid, "model_id": self.model_id,
            "model_name": self.model_name, "manufacturer": self.manufacturer,
            "online": self.online, "detail": self.detail,
        }


# --------------------------------------------------------------------------
# Network primitives
# --------------------------------------------------------------------------

def _run(cmd: Sequence[str], timeout: float = 10.0) -> str:
    try:
        result = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        log.debug("%s failed: %s", " ".join(cmd), exc)
        return ""
    if result.returncode != 0:
        log.debug("%s -> rc=%s %s", " ".join(cmd), result.returncode,
                  (result.stderr or "").strip())
        return ""
    return result.stdout


def wifi_interface() -> Optional[str]:
    out = _run(["nmcli", "-t", "-f", "DEVICE,TYPE", "device", "status"], timeout=5)
    for line in out.splitlines():
        device, _, dev_type = line.partition(":")
        if dev_type == "wifi":
            return device
    return None


def local_ipv4(iface: Optional[str] = None) -> Optional[str]:
    """Return ``a.b.c.d/prefix`` of the Wi-Fi interface."""
    iface = iface or wifi_interface()
    if not iface:
        return None
    out = _run(["ip", "-4", "-o", "addr", "show", "dev", iface], timeout=5)
    match = re.search(r"inet (\d+\.\d+\.\d+\.\d+)/(\d+)", out)
    return f"{match.group(1)}/{match.group(2)}" if match else None


def default_gateway() -> Optional[str]:
    out = _run(["ip", "route", "show", "default"], timeout=5)
    match = re.search(r"via (\d+\.\d+\.\d+\.\d+)", out)
    return match.group(1) if match else None


def tcp_port_open(host: str, port: int = CAMERA_PORT, timeout: float = 0.6) -> bool:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
            sock.settimeout(timeout)
            return sock.connect_ex((host, port)) == 0
    except OSError:
        return False


def probe_camera(host: str, port: int = CAMERA_PORT,
                 timeout: float = 2.5) -> Optional[sony_protocol.DeviceInfo]:
    """Fetch dd.xml / DmsDescPush.xml and return DeviceInfo when a Sony camera answers."""
    client = sony_protocol.SonyCameraClient(host, port, timeout=timeout)
    try:
        device = client.get_device_info()
    except sony_protocol.SonyProtocolError as exc:
        log.debug("No camera at %s:%s (%s)", host, port, exc)
        return None
    finally:
        client.close()
    if not device.friendly_name and not device.is_sony:
        return None
    return device


def _candidate_from_device(device: sony_protocol.DeviceInfo, source: str,
                           ssid: str = "") -> Candidate:
    spec = camera_registry.lookup(device.model_id)
    return Candidate(
        host=device.host, port=device.port, source=source, ssid=ssid,
        model_id=device.model_id,
        model_name=spec.model_name if spec else device.model_id,
        manufacturer=device.manufacturer, online=True,
        detail=f"{device.manufacturer} {device.model_name}".strip(),
        device=device,
    )


def locate_camera(extra_hosts: Sequence[str] = (),
                  on_status: Optional[Callable[[str], None]] = None,
                  timeout: float = 2.0) -> Optional[Candidate]:
    """Quickly find a camera HTTP API on well-known addresses.

    Probes the classic ``192.168.122.1`` address first, then the current
    default gateway and a few common camera AP addresses.
    """
    candidates: List[str] = ["192.168.122.1"]
    gateway = default_gateway()
    if gateway:
        candidates.append(gateway)
    candidates.extend(["192.168.0.1", "192.168.1.1", "10.0.0.1"])
    candidates.extend(extra_hosts)
    seen = set()
    for host in candidates:
        if not host or host in seen:
            continue
        seen.add(host)
        if on_status:
            on_status(f"Probing {host}:{CAMERA_PORT}…")
        device = probe_camera(host, CAMERA_PORT, timeout)
        if device is not None:
            return _candidate_from_device(device, "current-network")
    return None


# --------------------------------------------------------------------------
# LAN scan
# --------------------------------------------------------------------------

def _scan_hosts_socket(hosts: List[str], port: int, timeout: float = 0.5,
                       workers: int = 64) -> List[str]:
    found: List[str] = []
    with ThreadPoolExecutor(max_workers=workers) as pool:
        futures = {pool.submit(tcp_port_open, host, port, timeout): host for host in hosts}
        for future in as_completed(futures):
            if future.result():
                found.append(futures[future])
    return found


def _scan_hosts_nmap(cidr: str, port: int) -> List[str]:
    out = _run(["nmap", "-Pn", "-n", "-T4", "--host-timeout", "3s", "--max-retries", "1",
                "-p", str(port), "--open", "-oG", "-", cidr], timeout=45)
    hosts: List[str] = []
    for line in out.splitlines():
        if not line.startswith("Host:") or f"{port}/open" not in line:
            continue
        parts = line.split()
        if len(parts) > 1:
            hosts.append(parts[1])
    return hosts


def scan_lan(port: int = CAMERA_PORT,
             on_status: Optional[Callable[[str], None]] = None,
             should_stop: Optional[Callable[[], bool]] = None) -> List[Candidate]:
    """Scan the local /24 for hosts with the camera API port open."""
    iface = wifi_interface()
    address = local_ipv4(iface)
    if not address:
        log.info("No IPv4 address on Wi-Fi interface; skipping LAN scan")
        return []
    ip, _, prefix = address.partition("/")
    octets = ip.split(".")
    if len(octets) != 4:
        return []
    base = ".".join(octets[:3])
    cidr = f"{base}.0/24" if prefix == "24" else address

    if on_status:
        on_status(f"Scanning local network {cidr} for Sony cameras…")
    if shutil.which("nmap"):
        hosts = _scan_hosts_nmap(cidr, port)
    else:
        hosts = _scan_hosts_socket([f"{base}.{i}" for i in range(1, 255)], port)
    if should_stop and should_stop():
        return []

    results: List[Candidate] = []
    for host in hosts:
        if should_stop and should_stop():
            break
        device = probe_camera(host, port)
        if device is not None:
            results.append(_candidate_from_device(device, "current-network"))
    return results


# --------------------------------------------------------------------------
# Wi-Fi scan (Sony access points)
# --------------------------------------------------------------------------

def scan_wifi_networks(iface: Optional[str] = None,
                       rescan: bool = True) -> List[Tuple[str, int, str]]:
    """Return ``[(ssid, signal, security)]`` from NetworkManager."""
    cmd = ["nmcli", "-t", "-e", "no", "-f", "SSID,SIGNAL,SECURITY", "device", "wifi", "list"]
    if rescan:
        cmd.append("--rescan")
        cmd.append("yes")
    out = _run(cmd, timeout=25)
    networks: List[Tuple[str, int, str]] = []
    for line in out.splitlines():
        parts = line.rsplit(":", 2)
        if len(parts) != 3:
            continue
        ssid, signal_text, security = parts[0].strip(), parts[1], parts[2]
        if not ssid:
            continue
        try:
            signal = int(signal_text)
        except ValueError:
            signal = 0
        networks.append((ssid, signal, security))
    return networks


def scan_camera_ssids(networks: Optional[List[Tuple[str, int, str]]] = None,
                      on_status: Optional[Callable[[str], None]] = None) -> List[Candidate]:
    """List Sony camera access points seen in the Wi-Fi scan."""
    if networks is None:
        if on_status:
            on_status("Scanning Wi-Fi networks for Sony camera access points…")
        networks = scan_wifi_networks()
        if not any(camera_registry.is_sony_camera_ssid(n[0]) for n in networks):
            # nmcli --rescan occasionally returns an empty/partial list while the
            # radio is busy; give the driver a moment and try once more.
            time.sleep(1.5)
            networks = scan_wifi_networks(rescan=False)
    candidates: List[Candidate] = []
    seen_ssids = set()
    for ssid, signal, security in networks:
        if ssid in seen_ssids or not camera_registry.is_sony_camera_ssid(ssid):
            continue
        seen_ssids.add(ssid)
        model_id, spec = camera_registry.identify_from_ssid(ssid)
        candidates.append(Candidate(
            host="", port=CAMERA_PORT, source="camera-wifi", ssid=ssid,
            model_id=model_id or "", model_name=spec.model_name if spec else "",
            manufacturer="Sony", online=False,
            detail=f"signal {signal}% · {security or 'open'}",
        ))
    return candidates


# --------------------------------------------------------------------------
# Orchestrator
# --------------------------------------------------------------------------

def discover(on_status: Optional[Callable[[str], None]] = None,
             on_candidate: Optional[Callable[[Candidate], None]] = None,
             should_stop: Optional[Callable[[], bool]] = None,
             include_lan_scan: bool = True,
             include_wifi_scan: bool = True) -> List[Candidate]:
    """Discover Sony cameras on the current network and nearby Wi-Fi APs."""
    results: List[Candidate] = []

    def emit(candidate: Candidate) -> None:
        results.append(candidate)
        if on_candidate:
            on_candidate(candidate)

    def stopped() -> bool:
        return bool(should_stop and should_stop())

    # 1. quick well-known address probe
    quick = locate_camera(on_status=on_status)
    if quick is not None:
        emit(quick)

    # 2. LAN port scan (skipped when the camera is already answering)
    if include_lan_scan and not quick and not stopped():
        for candidate in scan_lan(CAMERA_PORT, on_status=on_status, should_stop=should_stop):
            if not any(c.host == candidate.host for c in results):
                emit(candidate)

    # 3. Sony camera access points in Wi-Fi scan results
    if include_wifi_scan and not stopped():
        for candidate in scan_camera_ssids(on_status=on_status):
            if not any(c.ssid == candidate.ssid for c in results):
                emit(candidate)

    if on_status:
        online = sum(1 for c in results if c.online)
        on_status(f"Scan finished: {online} reachable camera(s), "
                  f"{len(results) - online} camera Wi-Fi network(s)")
    return results
