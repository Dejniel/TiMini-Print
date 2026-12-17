"""Native PeriPage A40 SD raster jobs, independent of the Luck/D80 dialect."""

from __future__ import annotations

from ...raster import PixelFormat
from ..plan import ProtocolPlan
from ..types import ImageEncoding, ImagePipelineConfig, PaperMode
from .base import PrintJobRequest, ProtocolBehavior
from .bitmap import build_gs_v0_blocks

_INIT = bytes.fromhex("10 ff fe 01") + bytes(12)
_END = bytes.fromhex("10 ff fe 45")
_FEED_DOTS = 80


def build_job(request: PrintJobRequest) -> ProtocolPlan:
    """Frame MSB-first BW1 rasters for A40 SD; construction performs no I/O.

    Continuous render fragments share initialization and finalization. Each
    native bitmap block contains at most 255 rows; the high height byte is zero.
    Only the 203 dpi A40 SD width is supported, not A40 HD or other models.
    """
    if request.protocol_variant != "a40_sd":
        raise ValueError(f"Unsupported PeriPage variant: {request.protocol_variant}")
    raster = request.require_raster(PixelFormat.BW1)
    raster.validate()
    if raster.width > 1728:
        raise ValueError("PeriPage A40 SD raster width exceeds 1728 pixels")
    if not 1 <= request.blackening <= 5:
        raise ValueError("PeriPage darkness must be between 1 and 5")
    payload = bytearray()
    if request.starts_media_page:
        payload += _INIT
        payload += b"\x10\xff\x10\x00" + bytes([request.blackening])
    payload += build_gs_v0_blocks(raster, max_lines_per_block=255, lsb_first=False)
    if request.ends_media_page:
        payload += b"\x1b\x4a" + bytes([_FEED_DOTS])
        payload += _END
    return ProtocolPlan.stream(bytes(payload))


BEHAVIOR = ProtocolBehavior(
    print_controls=("density",),
    default_image_pipeline=ImagePipelineConfig(
        formats=(PixelFormat.BW1,), encoding=ImageEncoding.PERIPAGE_RAW,
    ),
    image_encoding_support={ImageEncoding.PERIPAGE_RAW: (PixelFormat.BW1,)},
    supported_protocol_variants=("a40_sd",),
    supported_paper_modes=(PaperMode.PLAIN,),
    job_builder=build_job,
)
