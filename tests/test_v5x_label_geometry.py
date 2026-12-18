import io
from dataclasses import replace

import pytest
from PIL import Image

from timiniprint.devices import PrinterCatalog
from timiniprint.devices.profiles import PaperPreset
from timiniprint.printing.document_renderer import DocumentRenderer, RenderDocument
from timiniprint.printing.paper import ResolvedPaper, apply_paper_layout_to_raster_set
from timiniprint.printing.settings import ImageMode, PrintSettings
from timiniprint.protocol import PrinterProtocol
from timiniprint.protocol.families.bitmap import apply_raster_x_origin
from timiniprint.protocol.families.v5x import split_print_stream
from timiniprint.raster import PixelFormat, RasterBuffer, RasterSet


LABELS = ((40, 20, 295, 147, 48, 0), (50, 15, 376, 112, 2, 0),
          (50, 70, 378, 529, 3, 6), (50, 30, 374, 224, -5, 15))


@pytest.mark.parametrize("width_mm,height_mm,width,height,left,top", LABELS)
@pytest.mark.parametrize("image_mode", [ImageMode.THRESHOLD, ImageMode.GRAYSCALE])
def test_bh03_label_canvas_preview_and_wire_geometry(width_mm, height_mm, width, height, left, top, image_mode):
    catalog = PrinterCatalog.load()
    device = catalog.detect_device("BH03")
    key = f"v5x_label_v2_{width_mm}x{height_mm}"
    paper = device.profile.paper_preset(key)
    assert (paper.render_width_px, paper.render_height_px, paper.left_padding_px, paper.top_padding_px) == (width, height, left, top)
    assert (paper.nominal_width_mm, paper.nominal_height_mm) == (width_mm, height_mm)
    assert paper.paper_height_px == height_mm * 8
    assert paper.raster_height_px == height + top
    assert device.profile.default_paper_preset.key == "plain_384r"
    settings = PrintSettings(paper_preset_key=key, image_mode=image_mode,
                             trim_side_margins=False, trim_top_bottom_margins=False)
    source = Image.new("RGB", (width, height), "black")
    renderer = DocumentRenderer(image_loader=lambda path: source.copy())
    plan = renderer.plan_document(RenderDocument("label.png"), device, settings)
    rendered = renderer.print_page(plan, plan.pages[0], device, settings)
    preview = renderer.preview_page(plan, plan.pages[0], device, settings)
    expected = Image.new("RGB", (384, height + top), "white")
    expected.paste(source, (left, top))
    assert Image.open(io.BytesIO(preview.png)).convert("RGB").tobytes() == expected.tobytes()
    stream = split_print_stream(PrinterProtocol(device).build_job(
        rendered.raster_set, is_text=False, paper_preset_key=key,
        image_pipeline=rendered.image_pipeline,
    ).payload)
    assert int.from_bytes(stream.commands[-1][6:8], "little") == expected.height
    expected_pixels = expected.convert("L").tobytes()
    expected_wire = bytes(sum((value < 128) << bit for bit, value in enumerate(expected_pixels[offset:offset + 8]))
                          for offset in range(0, len(expected_pixels), 8))
    if image_mode is ImageMode.GRAYSCALE:
        expected_wire = bytes(((15 if expected_pixels[offset] < 128 else 0) << 4)
                              | (15 if expected_pixels[offset + 1] < 128 else 0)
                              for offset in range(0, len(expected_pixels), 2))
    assert stream.bulk_payload == expected_wire
    restored = catalog.device_from_printer_config(catalog.serialize_printer_config(device))
    assert restored.profile.paper_presets == device.profile.paper_presets
    assert restored.protocol_variant == device.protocol_variant


@pytest.mark.parametrize("fmt,black,white", [(PixelFormat.BW1, 1, 0), (PixelFormat.GRAY4, 15, 0), (PixelFormat.GRAY8, 0, 255)])
def test_signed_origins_crop_each_format_without_rescaling(fmt, black, white):
    source = RasterBuffer([black, white, black, white, white, black, white, black], 4, fmt)
    cropped = apply_raster_x_origin(RasterSet.from_single(source), -1).require(fmt)
    assert (cropped.width, cropped.height) == (3, 2)
    assert list(cropped.pixels) == [white, black, white, black, white, black]
    paper = ResolvedPaper("crop", "crop", None, 4, 4, top_padding_px=-1, raster_height_px=1)
    result = apply_paper_layout_to_raster_set(RasterSet.from_single(source), paper).require(fmt)
    assert list(result.pixels) == list(source.pixels[4:])
    # Equal input/output dimensions must not skip the crop-and-fill transform.
    result = apply_paper_layout_to_raster_set(
        RasterSet.from_single(source), replace(paper, raster_height_px=2),
    ).require(fmt)
    assert list(result.pixels) == list(source.pixels[4:]) + [white] * 4


def test_origins_cannot_clip_the_entire_content_box():
    for fields in ({"left_padding_px": -4}, {"render_height_px": 2, "top_padding_px": -2}):
        with pytest.raises(ValueError, match="clips all content"):
            PaperPreset("invalid", "invalid", 4, 4, **fields)
    with pytest.raises(ValueError, match="clips all columns"):
        apply_raster_x_origin(RasterSet.from_single(RasterBuffer([0] * 4, 4)), -4)


def test_ordinary_v5x_label_presets_keep_their_existing_geometry():
    paper = PrinterCatalog.load().detect_device("MXW01").profile.paper_preset("v5x_tag_40x20")
    assert (paper.render_width_px, paper.render_height_px, paper.left_padding_px, paper.top_padding_px) == (320, 160, None, 0)
