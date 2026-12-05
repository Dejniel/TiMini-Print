from __future__ import annotations

from dataclasses import dataclass, replace
from enum import Enum
from typing import TYPE_CHECKING, Callable, Optional, Tuple, Union

from ..protocol.family import ProtocolFamily
from ..protocol.types import ImagePipelineConfig
from .bluetooth_profiles import BleTransportProfile, get_ble_transport_profile

if TYPE_CHECKING:
    from .profiles import PrinterProfile, RuntimeSettings


class BluetoothEndpointTransport(str, Enum):
    """Bluetooth transport flavor used by a discovered endpoint."""

    CLASSIC = "classic"
    BLE = "ble"


@dataclass(frozen=True)
class BluetoothEndpoint:
    """One concrete Bluetooth endpoint returned by discovery."""

    name: str
    address: str
    paired: Optional[bool] = None
    transport: BluetoothEndpointTransport = BluetoothEndpointTransport.CLASSIC
    # Raw AD type 0xFF values, including the two-byte company identifier.
    manufacturer_data: Tuple[bytes, ...] = ()


@dataclass(frozen=True)
class BluetoothTarget:
    """Grouped endpoints, optionally with an unconfirmed BLE connection candidate.

    ``ble_candidate`` is a connection hint, not identity or advertisement evidence.
    Raw target selection and probing use only the grouped endpoints.
    """

    classic_endpoint: Optional[BluetoothEndpoint]
    ble_endpoint: Optional[BluetoothEndpoint]
    display_address: str
    transport_badge: str
    ble_candidate: Optional[BluetoothEndpoint] = None

    def __post_init__(self) -> None:
        if self.ble_candidate is not None and (
            self.classic_endpoint is None or self.ble_endpoint is not None
            or self.ble_candidate.transport is not BluetoothEndpointTransport.BLE
        ):
            raise ValueError("A BLE candidate requires a Classic-only target and a BLE endpoint")

    @property
    def paired(self) -> Optional[bool]:
        paired_states = []
        if self.classic_endpoint is not None:
            paired_states.append(self.classic_endpoint.paired)
        if self.ble_endpoint is not None:
            paired_states.append(self.ble_endpoint.paired)
        if any(state is True for state in paired_states):
            return True
        if any(state is False for state in paired_states):
            return False
        return None

    @property
    def manufacturer_data(self) -> Tuple[bytes, ...]:
        """Stored advertisement evidence, preferring the BLE endpoint.

        A Classic peer may retain evidence shared during discovery.
        """
        for endpoint in (self.ble_endpoint, self.classic_endpoint):
            if endpoint is not None and endpoint.manufacturer_data:
                return endpoint.manufacturer_data
        return ()

    def ordered_endpoints(self, *, prefer_spp: bool) -> list[BluetoothEndpoint]:
        """Order grouped endpoints only; connection plans may also use ble_candidate."""
        ordered = []
        transports = (
            (BluetoothEndpointTransport.CLASSIC, self.classic_endpoint),
            (BluetoothEndpointTransport.BLE, self.ble_endpoint),
        )
        if not prefer_spp:
            transports = tuple(reversed(transports))
        for _transport, endpoint in transports:
            if endpoint is not None:
                ordered.append(endpoint)
        return ordered


@dataclass(frozen=True)
class SerialTarget:
    """Serial transport target used by serial connectors."""

    path: str
    baud_rate: int = 115200


TransportTarget = Union[BluetoothTarget, SerialTarget]


@dataclass(frozen=True)
class PrinterDevice:
    """Immutable printer description, not a live connection or status snapshot.

    The profile supplies geometry/defaults; the family, variant and image
    pipeline select the recipe. ``transport_target=None`` allows offline job
    building but supplies no connection destination. ``model_key`` identifies
    a catalog model and can be empty for profile-only construction.

    Discovery may return provisional geometry. After connecting, use the device
    returned by ``ConnectedPrinter.printer_device()`` for printing and controls.
    """

    display_name: str
    profile: "PrinterProfile"
    protocol_family: ProtocolFamily
    protocol_variant: Optional[str]
    image_pipeline: ImagePipelineConfig
    runtime_settings: Optional["RuntimeSettings"] = None
    transport_target: Optional[TransportTarget] = None
    model_key: str = ""
    origin_ids: Tuple[str, ...] = ()
    # Serializable runtime preparation policy; None uses the ordinary factory.
    preparation_recipe: Optional[str] = None

    @property
    def name(self) -> str:
        return self.display_name

    @property
    def advertised_names(self) -> tuple[str, ...]:
        """Endpoint names for runtime rules, preserving case and whitespace.

        Grouped Classic/BLE names take precedence over the UI label; an
        unconfirmed BLE candidate is not identity evidence. With no advertised
        name, manual/offline devices retain their supplied name hint.
        Catalog detection still matches raw endpoints, not this fallback.
        """
        if isinstance(self.transport_target, BluetoothTarget):
            names = tuple(dict.fromkeys(
                endpoint.name
                for endpoint in (self.transport_target.classic_endpoint, self.transport_target.ble_endpoint)
                if endpoint is not None and endpoint.name
            ))
            if names:
                return names
        return (self.display_name,)

    @property
    def profile_key(self) -> str:
        return self.profile.profile_key

    @property
    def address(self) -> str:
        target = self.transport_target
        if isinstance(target, BluetoothTarget):
            return target.display_address
        if isinstance(target, SerialTarget):
            return target.path
        return ""

    @property
    def paired(self) -> Optional[bool]:
        target = self.transport_target
        if isinstance(target, BluetoothTarget):
            return target.paired
        return None

    @property
    def transport_badge(self) -> str:
        target = self.transport_target
        if isinstance(target, BluetoothTarget):
            return target.transport_badge
        if isinstance(target, SerialTarget):
            return "[serial]"
        return ""

    @property
    def ble_transport_profile(self) -> BleTransportProfile:
        profile = get_ble_transport_profile(self.protocol_family, protocol_variant=self.protocol_variant)
        if self.profile.ble_bulk_chunk_cap is not None and profile.bulk_write is not None:
            return replace(
                profile,
                write_without_response_payload_reserve=0,
                bulk_write=replace(profile.bulk_write, chunk_cap=self.profile.ble_bulk_chunk_cap),
            )
        return profile

    def with_transport_target(self, transport_target: Optional[TransportTarget]) -> "PrinterDevice":
        """Return a copy of this device with a different transport target."""
        return replace(self, transport_target=transport_target)

    def with_protocol_variant(self, variant: str | None) -> "PrinterDevice":
        """Select one effective variant, keeping the exported profile consistent."""
        return replace(
            self,
            protocol_variant=variant,
            profile=replace(
                self.profile,
                protocol_default=replace(
                    self.profile.protocol_default,
                    type=self.protocol_family,
                    packets_type=variant,
                ),
            ),
        )

    def with_print_profile(
        self,
        profile: "PrinterProfile",
        *,
        image_pipeline: ImagePipelineConfig | None = None,
    ) -> "PrinterDevice":
        """Replace print defaults without changing this device's effective recipe.

        Geometry/profile refinements must not reset model-level protocol or
        raster overrides to the catalog template's defaults.
        """
        pipeline = image_pipeline if image_pipeline is not None else self.image_pipeline
        profile = replace(
            profile,
            protocol_default=replace(
                profile.protocol_default,
                type=self.protocol_family,
                packets_type=self.protocol_variant,
            ),
            default_image_pipeline=pipeline,
        )
        return replace(self, profile=profile, image_pipeline=pipeline)

    def resolve_for_connection(
        self,
        connected_device: "PrinterDevice",
        *,
        refine_profile: Callable[["PrinterProfile"], "PrinterProfile"] | None = None,
    ) -> "PrinterDevice":
        """Assemble the final device from a confirmed recipe and an open selection.

        This device owns identity, protocol, raster and runtime settings. Keep
        user profile overrides only when both selections use the same catalog
        profile; sharing a Bluetooth name or model key alone is not sufficient.
        Apply ``refine_profile`` afterwards so confirmed hardware constraints
        win over those overrides. It must be a pure profile transformation.

        Family preparation validates any manual recipe before calling this
        method. Connection address and stream settings always remain unchanged;
        runtime preparation must still validate the actual GATT bindings.
        """
        profile = (connected_device.profile if self.profile_key == connected_device.profile_key
                   else self.profile)
        if refine_profile is not None:
            profile = refine_profile(profile)
        selected = self.with_print_profile(profile)
        return replace(
            selected,
            display_name=connected_device.display_name,
            transport_target=connected_device.transport_target,
            preparation_recipe=connected_device.preparation_recipe,
            profile=replace(
                selected.profile,
                use_spp=connected_device.profile.use_spp,
                stream=connected_device.profile.stream,
                ble_mtu_request=connected_device.profile.ble_mtu_request,
                ble_bulk_chunk_cap=connected_device.profile.ble_bulk_chunk_cap,
            ),
        )
