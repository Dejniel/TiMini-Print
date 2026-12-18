from __future__ import annotations

from dataclasses import dataclass, replace
from typing import Optional, Tuple

from ..protocol.family import ProtocolFamily


@dataclass(frozen=True)
class BleBulkWriteProfile:
    char_uuid: str
    chunk_cap: int = 20
    write_delay_ms: int = 50
    flow_controlled: bool = False
    # Reserve only when the writer does not report its own WNR payload limit.
    fallback_payload_reserve: int = 0


@dataclass(frozen=True)
class BleGattLayout:
    """One explicit binding in a service; empty notify declares write-only I/O."""

    service_uuid: str
    write_char_uuid: str
    notify_char_uuid: str


@dataclass(frozen=True)
class BleTransportProfile:
    standard_chunk_cap: int = 20
    standard_write_delay_ms: int = 50
    preferred_service_uuid: str = ""
    preferred_write_char_uuid: str = ""
    # Bind this writer exactly, without falling back to unrelated UARTs.
    required_write_char_uuid: str = ""
    notify_char_uuid: str = ""
    # A separate runtime flow-control channel, not a printer reply stream.
    control_notify_char_uuid: str = ""
    # Subscribe every notify/indicate characteristic in these services.
    notify_service_uuids: Tuple[str, ...] = ()
    # Receive across services even when a GATT layout pins the primary endpoints.
    notify_all_services: bool = False
    prefer_generic_notify: bool = False
    flow_controlled_standard_write: bool = False
    flow_resume_timeout_s: Optional[float] = None
    bulk_write: Optional[BleBulkWriteProfile] = None
    # Some BLE writers need a smaller application chunk than the reported ATT
    # payload for write-without-response transfers.
    write_without_response_payload_reserve: int = 0
    # Ordered primary endpoint alternatives; bulk stays in the selected service.
    # notify_all_services may explicitly broaden reception, never writer selection.
    gatt_layouts: Tuple[BleGattLayout, ...] = ()


_FALLBACK_PROFILE = BleTransportProfile()

_LUCK_NORMAL_TRANSPORT_PROFILE = BleTransportProfile(prefer_generic_notify=True)

_TINY_TRANSPORT_PROFILE = BleTransportProfile(
    standard_chunk_cap=512,
    prefer_generic_notify=True,
    flow_controlled_standard_write=True,
    flow_resume_timeout_s=600.0,
)

_ELEPH_TRANSPORT_PROFILE = BleTransportProfile(
    preferred_service_uuid="000018f0-0000-1000-8000-00805f9b34fb",
    preferred_write_char_uuid="00002af1-0000-1000-8000-00805f9b34fb",
    notify_char_uuid="00002af0-0000-1000-8000-00805f9b34fb",
    standard_chunk_cap=20,
    standard_write_delay_ms=30,
)

_PHOMEMO_TRANSPORT_PROFILE = BleTransportProfile(
    preferred_service_uuid="0000ff00-0000-1000-8000-00805f9b34fb",
    required_write_char_uuid="0000ff02-0000-1000-8000-00805f9b34fb",
    notify_all_services=True,
    standard_chunk_cap=255,
    standard_write_delay_ms=20,
)

_PRINTMASTER_ESC_TRANSPORT_PROFILE = BleTransportProfile(
    preferred_service_uuid="0000ff00-0000-1000-8000-00805f9b34fb",
    preferred_write_char_uuid="0000ff02-0000-1000-8000-00805f9b34fb",
    prefer_generic_notify=True,
    standard_chunk_cap=128,
    standard_write_delay_ms=20,
)

_PROFILES = {
    ProtocolFamily.LUCK_NORMAL: _LUCK_NORMAL_TRANSPORT_PROFILE,
    ProtocolFamily.LUCK_NORMAL_A4: _LUCK_NORMAL_TRANSPORT_PROFILE,
    ProtocolFamily.TINY: _TINY_TRANSPORT_PROFILE,
    ProtocolFamily.TINY_PREFIXED: _TINY_TRANSPORT_PROFILE,
    ProtocolFamily.V5G: BleTransportProfile(
        prefer_generic_notify=True,
        standard_chunk_cap=56 * 8,
        standard_write_delay_ms=30,
        write_without_response_payload_reserve=5,
    ),
    ProtocolFamily.V5C: BleTransportProfile(
        prefer_generic_notify=True,
        flow_controlled_standard_write=True,
    ),
    ProtocolFamily.V5X: BleTransportProfile(
        preferred_service_uuid="0000ae30-0000-1000-8000-00805f9b34fb",
        notify_char_uuid="0000ae02-0000-1000-8000-00805f9b34fb",
        flow_resume_timeout_s=600.0,
        bulk_write=BleBulkWriteProfile(
            char_uuid="0000ae03-0000-1000-8000-00805f9b34fb",
            chunk_cap=480,
            write_delay_ms=30,
            flow_controlled=True,
            fallback_payload_reserve=5,
        ),
    ),
    ProtocolFamily.PHOMEMO_ESC: _PHOMEMO_TRANSPORT_PROFILE,
    ProtocolFamily.NIIMBOT: BleTransportProfile(
        preferred_service_uuid="e7810a71-73ae-499d-8c15-faa9aef0c3f2",
        prefer_generic_notify=True,
        standard_chunk_cap=20,
        standard_write_delay_ms=10,
    ),
    ProtocolFamily.TOPRINT_HPRT_ESC: BleTransportProfile(
        standard_chunk_cap=180,
        standard_write_delay_ms=10,
    ),
    ProtocolFamily.ELEPH_TSPL: _ELEPH_TRANSPORT_PROFILE,
    ProtocolFamily.ELEPH_ESC: _ELEPH_TRANSPORT_PROFILE,
    ProtocolFamily.TOPRINT_TSPL: BleTransportProfile(
        standard_chunk_cap=180,
        standard_write_delay_ms=10,
    ),
    ProtocolFamily.INSTAPRINT_CORE: BleTransportProfile(
        standard_chunk_cap=180,
        standard_write_delay_ms=10,
    ),
    ProtocolFamily.FUNNY_LX: BleTransportProfile(
        preferred_service_uuid="0000ffe6-0000-1000-8000-00805f9b34fb",
        preferred_write_char_uuid="0000ffe1-0000-1000-8000-00805f9b34fb",
        notify_char_uuid="0000ffe2-0000-1000-8000-00805f9b34fb",
        standard_chunk_cap=100,
        standard_write_delay_ms=0,
    ),
}

DEFAULT_BLE_TRANSPORT_PROFILE = _PROFILES[ProtocolFamily.TINY]

# Explicit vendor services take precedence over reserved UUID-range heuristics.
# Derived from the same channel descriptions used by ordinary connections.
KNOWN_BLE_SERVICE_UUIDS = frozenset(
    uuid.casefold()
    for profile in _PROFILES.values()
    for uuid in (profile.preferred_service_uuid, *(layout.service_uuid for layout in profile.gatt_layouts))
    if uuid
)


def get_ble_transport_profile(
    protocol_family: ProtocolFamily | str | None,
    *, protocol_variant: str | None = None,
) -> BleTransportProfile:
    family = ProtocolFamily.from_value(protocol_family)
    if family is ProtocolFamily.INSTAPRINT_CORE and protocol_variant in (None, "ctp500"):
        # CTP500 has no confirmed BLE flow control. Pace only this recipe,
        # rather than imposing a single unit's timing on another dialect.
        return replace(_PROFILES[family], standard_write_delay_ms=70)
    if family is ProtocolFamily.PHOMEMO_ESC and (protocol_variant or "").startswith("printmaster_"):
        return _PRINTMASTER_ESC_TRANSPORT_PROFILE
    return _PROFILES.get(family, _FALLBACK_PROFILE)
