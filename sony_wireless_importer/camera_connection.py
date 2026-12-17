"""Camera Wi-Fi connection handling via NetworkManager (nmcli) and secure
credential storage via the freedesktop.org Secret Service (GNOME Keyring)."""

from __future__ import annotations

import logging
import shutil
import subprocess
import time
from typing import Callable, List, Optional, Tuple

from . import camera_discovery

log = logging.getLogger(__name__)


class CameraConnectionError(Exception):
    """Raised when joining or leaving the camera's Wi-Fi access point fails."""


def nmcli_available() -> bool:
    return shutil.which("nmcli") is not None


def _nmcli(*args: str, timeout: float = 45.0) -> subprocess.CompletedProcess:
    try:
        return subprocess.run(["nmcli", *args], capture_output=True, text=True,
                              timeout=timeout)
    except (OSError, subprocess.SubprocessError) as exc:
        return subprocess.CompletedProcess(["nmcli", *args], 1, "", str(exc))


def current_connection(iface: Optional[str] = None) -> str:
    iface = iface or camera_discovery.wifi_interface()
    if not iface:
        return ""
    result = _nmcli("-t", "-e", "no", "-g", "GENERAL.CONNECTION", "device", "show", iface,
                    timeout=10)
    return result.stdout.strip() if result.returncode == 0 else ""


def find_profile_for_ssid(ssid: str) -> Optional[Tuple[str, str]]:
    """Find a saved NetworkManager profile for an SSID -> (name, uuid)."""
    result = _nmcli("-t", "-e", "no", "-f", "NAME,UUID,TYPE", "connection", "show", timeout=10)
    if result.returncode != 0:
        return None
    exact: Optional[Tuple[str, str]] = None
    loose: Optional[Tuple[str, str]] = None
    for line in result.stdout.splitlines():
        parts = line.rsplit(":", 2)
        if len(parts) != 3:
            continue
        name, uuid, conn_type = parts
        if conn_type != "802-11-wireless":
            continue
        if name == ssid:
            exact = (name, uuid)
        elif name.endswith(ssid) or name == f"Auto {ssid}":
            loose = loose or (name, uuid)
    return exact or loose


class CredentialStore:
    """Wi-Fi password storage backed by the Secret Service (never plaintext)."""

    SCHEMA_NAME = "org.sonywirelessimporter.CameraWifi"
    ATTRIBUTE = "ssid"

    def __init__(self) -> None:
        self._available: Optional[bool] = None

    def _backend(self):
        try:
            import gi
            gi.require_version("Secret", "1")
            from gi.repository import Secret
            schema = Secret.Schema.new(
                self.SCHEMA_NAME, Secret.SchemaFlags.NONE,
                {self.ATTRIBUTE: Secret.SchemaAttributeType.STRING})
            return Secret, schema
        except Exception as exc:
            log.info("Secret Service not available: %s", exc)
            return None, None

    def available(self) -> bool:
        if self._available is None:
            secret, schema = self._backend()
            self._available = secret is not None and schema is not None
        return self._available

    def lookup(self, ssid: str) -> Optional[str]:
        secret, schema = self._backend()
        if secret is None or not ssid:
            return None
        try:
            password = secret.password_lookup_sync(schema, {self.ATTRIBUTE: ssid}, None)
        except Exception as exc:
            log.warning("Credential lookup failed: %s", exc)
            return None
        return password or None

    def store(self, ssid: str, password: str) -> bool:
        secret, schema = self._backend()
        if secret is None:
            return False
        try:
            secret.password_store_sync(
                schema, {self.ATTRIBUTE: ssid}, secret.COLLECTION_DEFAULT,
                f"Sony camera Wi-Fi: {ssid}", password, None)
            return True
        except Exception as exc:
            log.warning("Could not store credential in keyring: %s", exc)
            return False

    def delete(self, ssid: str) -> None:
        secret, schema = self._backend()
        if secret is None:
            return
        try:
            secret.password_clear_sync(schema, {self.ATTRIBUTE: ssid}, None)
        except Exception as exc:
            log.debug("Credential delete failed: %s", exc)


class CameraSession:
    """Tracks Wi-Fi switching so the previous network is restored afterwards."""

    def __init__(self, iface: Optional[str] = None) -> None:
        self.iface = iface or camera_discovery.wifi_interface() or ""
        self.previous = current_connection(self.iface) if nmcli_available() else ""
        self.switched = False
        self.camera_ssid = ""

    @property
    def is_switched(self) -> bool:
        return self.switched

    def connect_to_camera_ap(self, ssid: str, password: Optional[str] = None,
                             on_status: Optional[Callable[[str], None]] = None) -> None:
        """Join the camera's Wi-Fi access point. Raises CameraConnectionError."""
        if not nmcli_available():
            raise CameraConnectionError("NetworkManager (nmcli) is not available on this system")
        if self.switched and self.camera_ssid == ssid:
            return  # already on this camera's access point

        status = on_status or (lambda _msg: None)
        # If we are leaving a previous network, remember it for restore.
        if not self.switched:
            self.previous = current_connection(self.iface)

        status(f"Connecting to camera Wi-Fi '{ssid}'…")
        profile = find_profile_for_ssid(ssid)
        if password and profile:
            _nmcli("connection", "modify", "uuid", profile[1], "wifi-sec.psk", password,
                   timeout=15)
            result = _nmcli("connection", "up", "uuid", profile[1], timeout=60)
        elif password:
            result = _nmcli("device", "wifi", "connect", ssid, "password", password,
                            "ifname", self.iface, timeout=60)
        elif profile:
            result = _nmcli("connection", "up", "uuid", profile[1], timeout=60)
        else:
            raise CameraConnectionError(
                f"No saved Wi-Fi profile for '{ssid}' and no password was supplied")

        if result.returncode != 0:
            message = (result.stderr or result.stdout or "").strip() or "nmcli failed"
            raise CameraConnectionError(f"Could not connect to '{ssid}': {message}")

        self.switched = True
        self.camera_ssid = ssid
        # Give DHCP/routing a moment to settle before probing the API.
        deadline = time.monotonic() + 8.0
        while time.monotonic() < deadline:
            if camera_discovery.local_ipv4(self.iface):
                break
            time.sleep(0.3)
        status(f"Connected to camera Wi-Fi '{ssid}'")

    def restore(self, on_status: Optional[Callable[[str], None]] = None,
                retries: int = 2) -> bool:
        """Reconnect to the Wi-Fi network that was active before the switch."""
        status = on_status or (lambda _msg: None)
        if not self.switched:
            return True
        target = self.previous
        if not target or target == self.camera_ssid or target == "--":
            self.switched = False
            self.camera_ssid = ""
            return True

        status(f"Restoring previous Wi-Fi '{target}'…")
        for attempt in range(retries + 1):
            result = _nmcli("connection", "up", "id", target, timeout=60)
            if result.returncode == 0:
                self.switched = False
                self.camera_ssid = ""
                status(f"Restored previous Wi-Fi '{target}'")
                return True
            log.info("Restore attempt %d for '%s' failed: %s", attempt + 1, target,
                     (result.stderr or "").strip())
            time.sleep(1.0)
        status(f"Could not restore '{target}' automatically — please reconnect manually")
        return False
