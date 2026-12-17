"""Synthetic wire vectors for the native PeriPage A40 SD protocol."""

from dataclasses import replace

import pytest

from timiniprint.protocol.families.base import PrintJobRequest
from timiniprint.protocol.families import get_protocol_behavior
from timiniprint.protocol.family import ProtocolFamily
from timiniprint.protocol.types import PageFlow, PaperMode
from timiniprint.raster import PixelFormat, RasterBuffer, RasterSet


def request_for(pixels, width, **overrides):
    behavior = get_protocol_behavior(ProtocolFamily.PERIPAGE)
    request = PrintJobRequest(
        raster_set=RasterSet.from_single(RasterBuffer(pixels, width, PixelFormat.BW1)),
        image_pipeline=behavior.default_image_pipeline, is_text=False,
        speed=None, energy=0, blackening=3, lsb_first=True,
        protocol_family=ProtocolFamily.PERIPAGE, protocol_variant="a40_sd",
        feed_padding=0, dev_dpi=203, paper_mode=PaperMode.PLAIN,
    )
    return replace(request, **overrides)


def encode(request):
    return get_protocol_behavior(ProtocolFamily.PERIPAGE).job_builder(request).payload


def test_complete_asymmetric_vector_and_white_byte_padding():
    pixels = [0] * 20
    for x, y in ((0, 0), (2, 0), (8, 0), (3, 1), (9, 1)):
        pixels[y * 10 + x] = 1
    assert encode(request_for(pixels, 10)) == bytes.fromhex(
        "10fffe01 000000000000000000000000 10ff100003 "
        "1d763000 0200 0200 a0801040 1b4a50 10fffe45"
    )


@pytest.mark.parametrize("height", [1, 254, 255, 256, 510, 511])
def test_block_boundaries_preserve_all_rows(height):
    payload = encode(request_for([1] * height, 1))
    offset = 21  # init and density
    remaining = height
    while remaining:
        rows = min(255, remaining)
        assert payload[offset:offset + 8] == b"\x1dv0\x00\x01\x00" + bytes([rows, 0])
        assert payload[offset + 8:offset + 8 + rows] == b"\x80" * rows
        offset += 8 + rows
        remaining -= rows
    assert payload[offset:] == bytes.fromhex("1b4a50 10fffe45")


def test_full_width_and_reject_oversized_raster():
    payload = encode(request_for([1] + [0] * 1727, 1728))
    assert payload[25:29] == bytes.fromhex("d800 0100")
    assert payload[29:245] == b"\x80" + bytes(215)
    with pytest.raises(ValueError, match="1728"):
        encode(request_for([0] * 1729, 1729))


@pytest.mark.parametrize("darkness", [1, 2, 3, 4, 5])
def test_darkness_is_not_inferred_from_other_protocols(darkness):
    assert encode(request_for([1], 1, blackening=darkness))[16:21] == bytes.fromhex("10ff1000") + bytes([darkness])


@pytest.mark.parametrize("darkness", [0, 6, -1])
def test_invalid_darkness_is_rejected(darkness):
    with pytest.raises(ValueError, match="darkness"):
        encode(request_for([1], 1, blackening=darkness))


def test_continuous_fragments_do_not_reset_or_feed_between_chunks():
    parts = [encode(request_for([1], 1, page_flow=PageFlow.CONTINUOUS,
                                page_index=i, page_count=3)) for i in (1, 2, 3)]
    bitmap = bytes.fromhex("1d763000 0100 0100 80")
    assert parts[0] == bytes.fromhex("10fffe01") + bytes(12) + bytes.fromhex("10ff100003") + bitmap
    assert parts[1] == bitmap
    assert parts[2] == bitmap + bytes.fromhex("1b4a50 10fffe45")


def test_unknown_variant_is_not_guessed():
    with pytest.raises(ValueError, match="variant"):
        encode(request_for([1], 1, protocol_variant="a40_hd"))
