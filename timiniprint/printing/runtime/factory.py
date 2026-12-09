from __future__ import annotations

from typing import TYPE_CHECKING

from ...protocol.family import ProtocolFamily
from .base import RuntimeController
from .eleph import ElephRuntimeController
from .funny_lx import FunnyLxRuntimeController
from .instaprint_core import InstaPrintCoreRuntimeController
from .luck_normal import LuckA41RuntimeController, LuckNormalRuntimeController, LuckTransactionController
from .niimbot import NiimbotRuntimeController, VersionedNiimbotRuntimeController
from .phomemo_esc import PhomemoEscRuntimeController
from .phomemo import PhomemoRuntimeController
from .toprint import ToPrintRuntimeController
from .tiny import TinyRuntimeController
from .v5c import V5CRuntimeController
from .v5g import V5GRuntimeController
from .v5x import V5XRuntimeController
from .yk_astra_p1 import AstraP1RuntimeController
from .xeasylabel import XEasyLabelRuntimeController

if TYPE_CHECKING:
    from ...devices import PrinterDevice


def runtime_controller_for_device(device: PrinterDevice) -> RuntimeController | None:
    if device.preparation_recipe is not None:
        raise ValueError(f"Unsupported preparation recipe {device.preparation_recipe!r}")
    if device.protocol_family in (ProtocolFamily.TOPRINT_TSPL, ProtocolFamily.TOPRINT_HPRT_ESC):
        return ToPrintRuntimeController()
    if device.protocol_family in (ProtocolFamily.ELEPH_TSPL, ProtocolFamily.ELEPH_ESC):
        return ElephRuntimeController()
    if device.protocol_family in {ProtocolFamily.TINY, ProtocolFamily.TINY_PREFIXED}:
        return TinyRuntimeController()
    if device.protocol_family is ProtocolFamily.V5G:
        return V5GRuntimeController(
            runtime_settings=device.runtime_settings,
        )
    if device.protocol_family is ProtocolFamily.V5X:
        return V5XRuntimeController()
    if device.protocol_family is ProtocolFamily.V5C:
        return V5CRuntimeController()
    if device.protocol_family is ProtocolFamily.NIIMBOT:
        if device.protocol_variant == "d11_auto":
            return VersionedNiimbotRuntimeController(
                variants={1: "d110", 2: "d110"}, fallback_variant="d11_v1"
            )
        return NiimbotRuntimeController()
    if device.protocol_family is ProtocolFamily.INSTAPRINT_CORE:
        return InstaPrintCoreRuntimeController()
    if device.protocol_family is ProtocolFamily.FUNNY_LX:
        return FunnyLxRuntimeController(bluetooth_address=device.address)
    if (
        device.protocol_family is ProtocolFamily.PHOMEMO_ESC
        and device.protocol_variant in {"printmaster_m110", "printmaster_m120"}
    ):
        return PhomemoEscRuntimeController()
    if device.protocol_family is ProtocolFamily.PHOMEMO_ESC:
        return PhomemoRuntimeController()
    if device.protocol_family is ProtocolFamily.YK_ASTRA_P1:
        if device.protocol_variant == "xeasylabel_hp6_c":
            return XEasyLabelRuntimeController(check_cutter=True)
        return AstraP1RuntimeController(
            paper_query_on_valid=device.protocol_variant == "s001",
        )
    if (
        device.protocol_family is ProtocolFamily.LUCK_NORMAL
        and device.protocol_variant in {"lujiang_normal", "lujiang_normal_h"}
    ):
        return LuckNormalRuntimeController(protocol_variant=device.protocol_variant)
    if device.protocol_family is ProtocolFamily.LUCK_NORMAL_A4 and device.protocol_variant == "luckp_a41":
        return LuckA41RuntimeController()
    if device.protocol_family in {ProtocolFamily.LUCK_NORMAL, ProtocolFamily.LUCK_NORMAL_A4}:
        return LuckTransactionController()
    return None
