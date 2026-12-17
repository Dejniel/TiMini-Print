"""A40 SD is an explicit choice: the advertised name does not identify DPI."""

import pytest

from timiniprint.devices import PrinterCatalog
from timiniprint.protocol import PrinterProtocol, ProtocolFamily
from timiniprint.protocol.types import ImageEncoding, PaperMode
from timiniprint.raster import PixelFormat, RasterBuffer, RasterSet


def test_sd_profile_is_manual_and_separate_from_luck_d80():
    catalog = PrinterCatalog.load()
    device = catalog.device_from_model("peripage_a40_sd")
    assert device.protocol_family is ProtocolFamily.PERIPAGE
    assert device.protocol_variant == "a40_sd"
    assert device.profile.dev_dpi == 203
    assert device.profile.use_spp
    assert device.image_pipeline.encoding is ImageEncoding.PERIPAGE_RAW
    paper = device.profile.paper_presets[0]
    assert paper.paper_width_px == paper.render_width_px == 1728
    assert paper.paper_mode is PaperMode.PLAIN
    assert catalog.detect_device("PPG_A40_ABCD") is None
    assert catalog.detect_device("PPG_A40_ABCD_BLE") is None
    assert catalog.detect_device("D80_ABCD").model_key == "luck_d80"


def test_catalog_builds_native_job_through_public_contract():
    protocol = PrinterProtocol(PrinterCatalog.load().device_from_model("peripage_a40_sd"))
    job = protocol.build_job(
        RasterSet.from_single(RasterBuffer([1, 0, 0, 0, 0, 0, 0, 1], 8, PixelFormat.BW1)),
        is_text=False,
    )
    assert job.payload == bytes.fromhex(
        "10fffe01 000000000000000000000000 10ff100003 "
        "1d763000 0100 0100 81 1b4a50 10fffe45"
    )
    assert not job.steps  # No guessed Luck-style ACKs or completion queries.
    with pytest.raises(ValueError):
        protocol.build_job(
            RasterSet.from_single(RasterBuffer([1], 1, PixelFormat.BW1)),
            is_text=False, image_encoding_override=ImageEncoding.LUCK_NORMAL_COMPRESSED,
        )
