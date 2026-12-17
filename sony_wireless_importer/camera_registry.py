"""Registry of Sony camera models and compatibility status.

Only models that have actually been verified against a real camera are
marked ``verified``.  Models listed as working by the upstream
ImagingEdge4Linux contributors are recorded as ``reported`` (unverified by
this application).  Everything else is ``unverified`` and the GUI says so
explicitly.
"""

from __future__ import annotations

import logging
import re
from dataclasses import dataclass, field
from typing import Dict, List, Optional, Tuple

log = logging.getLogger(__name__)

VERIFIED = "verified"
REPORTED = "reported"
UNVERIFIED = "unverified"

COMMON_LIMITATIONS = (
    "Sony's 'Send to Smartphone' API is a DLNA media server: for RAW-only shots "
    "the camera usually serves only JPEG derivatives (JPEG_SM / JPEG_LRG / JPEG_TN), "
    "not the original .ARW file.",
    "The camera's DLNA server is treated as read-only: nothing on the SD card is "
    "ever modified or deleted.",
    "While connected to the camera's access point the computer has no internet "
    "access; the previous Wi-Fi connection is restored after the import.",
    "Large RAW files are slow over Wi-Fi; for critical RAW transfers prefer USB "
    "or an SD card reader.",
)

RAW_UNAVAILABLE_NOTE = (
    "Live check (ILCE-6400 v2.00): the API lists ARW-titled items but offers only "
    "JPEG derivatives (JPEG_SM/LRG/TN), so original .ARW files cannot be downloaded "
    "over Wi-Fi. Such items are saved as clearly marked '*.preview.JPG' previews, "
    "never as '.ARW'. Use USB or an SD card reader for RAW."
)


@dataclass(frozen=True)
class CameraSpec:
    model_id: str
    model_name: str
    verification: str = UNVERIFIED
    aliases: Tuple[str, ...] = ()
    protocols: Tuple[str, ...] = ("Sony DLNA/SOAP ContentDirectory:1 ('Send to Smartphone')",)
    transfer_modes: Tuple[str, ...] = ("pull (PhotoRoot)",)
    formats: Tuple[str, ...] = ("jpeg",)
    raw_over_wifi: bool = False
    limitations: Tuple[str, ...] = COMMON_LIMITATIONS
    notes: str = ""

    @property
    def is_verified(self) -> bool:
        return self.verification == VERIFIED


S = CameraSpec

REGISTRY: Tuple[CameraSpec, ...] = (
    S(
        model_id="ILCE-6400",
        model_name="Sony α6400",
        verification=VERIFIED,
        protocols=(
            "Sony DLNA/SOAP ContentDirectory:1 ('Send to Smartphone')",
            "UPnP device description :64321 (dd.xml)",
        ),
        transfer_modes=("pull (PhotoRoot)", "push (PushRoot, when camera offers it)"),
        formats=("jpeg",),
        raw_over_wifi=False,
        limitations=COMMON_LIMITATIONS + (RAW_UNAVAILABLE_NOTE,),
        notes="Verified live: access point DIRECT-xxxx:ILCE-6400, API at "
              "192.168.122.1:64321, DHCP lease in 192.168.0.0/16, firmware v2.00.",
    ),
    S("ILCE-6600", "Sony α6600", REPORTED, formats=("jpeg",)),
    S("ILCE-6000", "Sony α6000", REPORTED, formats=("jpeg",)),
    S("ILCE-7S", "Sony α7S", REPORTED, formats=("jpeg",)),
    S("ILCA-77M2", "Sony α77 II", REPORTED, formats=("jpeg",)),
    S("DSC-HX90V", "Sony Cyber-shot HX90V", REPORTED, formats=("jpeg",)),
    S("DSC-HX99", "Sony Cyber-shot HX99", REPORTED, formats=("jpeg",)),
    S("DSC-RX100M3", "Sony Cyber-shot RX100 III", REPORTED,
      aliases=("DSC-RX100-M3", "RX100M3"), formats=("jpeg",)),
    S("DSC-RX100M6", "Sony Cyber-shot RX100 VI", REPORTED,
      aliases=("RX100M6",), formats=("jpeg",)),
    S("DSC-RX100M7", "Sony Cyber-shot RX100 VII", REPORTED,
      aliases=("RX100M7",), formats=("jpeg",)),
    S("DSC-WX300", "Sony Cyber-shot WX300", REPORTED, formats=("jpeg",)),
    S("DSC-WX350", "Sony Cyber-shot WX350", REPORTED, formats=("jpeg",)),
    S("DSC-RX10M4", "Sony Cyber-shot RX10 IV", REPORTED,
      aliases=("RX10 IV", "RX10IV", "RX10M4"), formats=("jpeg",)),
)


def _norm(text: str) -> str:
    return "".join(ch for ch in (text or "").upper() if ch.isalnum())


_INDEX: Dict[str, CameraSpec] = {}
for _spec in REGISTRY:
    _INDEX[_norm(_spec.model_id)] = _spec
    for _alias in _spec.aliases:
        _INDEX.setdefault(_norm(_alias), _spec)


def lookup(model_id: str) -> Optional[CameraSpec]:
    """Return the registry entry for a model id (e.g. ``ILCE-6400``)."""
    if not model_id:
        return None
    return _INDEX.get(_norm(model_id))


#: Prefixes used by Sony cameras in their access-point SSID suffix
#: (``DIRECT-xxxx:ILCE-6400``).
_SONY_SSID_SUFFIX = re.compile(
    r"^(ILCE|ILCA|SLT|NEX|DSC|ZV|FX|RX)[-A-Z0-9]*$", re.IGNORECASE)


def identify_from_ssid(ssid: str):
    """``DIRECT-EGE1:ILCE-6400`` -> ('ILCE-6400', spec_or_None)."""
    if not ssid or ":" not in ssid:
        return None, None
    suffix = ssid.rsplit(":", 1)[1].strip()
    if not suffix or not _SONY_SSID_SUFFIX.match(suffix):
        return None, None
    return suffix, lookup(suffix)


def is_sony_camera_ssid(ssid: str) -> bool:
    if not ssid or not ssid.upper().startswith("DIRECT-"):
        return False
    model_id, _ = identify_from_ssid(ssid)
    return model_id is not None


def describe_unknown(model_id: str) -> str:
    return (
        f"'{model_id}' is not in the verified camera registry. The importer can "
        "still try the generic Sony DLNA/SOAP 'Send to Smartphone' protocol, but "
        "behaviour, supported formats and RAW availability are unverified for "
        "this model. Please check the downloaded files carefully."
    )


@dataclass
class Capabilities:
    model_id: str
    model_name: str
    manufacturer: str
    verification: str
    spec: Optional[CameraSpec] = None
    pull_supported: bool = False
    push_supported: bool = False
    pushlist_service: bool = False
    formats: Tuple[str, ...] = ()
    warnings: List[str] = field(default_factory=list)
    limitations: Tuple[str, ...] = ()

    @property
    def display_name(self) -> str:
        if self.spec and self.spec.model_name:
            return f"{self.spec.model_name} ({self.model_id})"
        return self.model_id or "Unknown camera"

    @property
    def is_verified(self) -> bool:
        return self.verification == VERIFIED


def build_capabilities(device, client=None) -> Capabilities:
    """Combine a probed DeviceInfo with the registry."""
    model_id = (device.model_id if device else "") or "Unknown"
    spec = lookup(model_id)
    caps = Capabilities(
        model_id=model_id,
        model_name=spec.model_name if spec else model_id,
        manufacturer=(device.manufacturer if device else "") or "Sony",
        verification=spec.verification if spec else UNVERIFIED,
        spec=spec,
        pull_supported=True,  # PhotoRoot is browsable whenever dd.xml answers
        formats=spec.formats if spec else ("jpeg",),
        limitations=spec.limitations if spec else COMMON_LIMITATIONS,
    )
    if device and client is not None:
        caps.pushlist_service = client.pushlist_endpoint_available()
        try:
            client.browse_page("PushRoot", 0, 1)
            caps.push_supported = True
        except Exception:
            caps.push_supported = False
    if spec is None:
        caps.warnings.append(describe_unknown(model_id))
    elif spec.verification == REPORTED:
        caps.warnings.append(
            f"{spec.model_name} is reported to work by upstream users but has "
            "not been verified with this application."
        )
    return caps
