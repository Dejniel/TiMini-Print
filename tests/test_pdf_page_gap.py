"""PDF spacing is paper travel, not content for fitting or preprocessing."""

from dataclasses import replace
from io import BytesIO
from random import Random
from unittest.mock import patch

from PIL import Image
import pytest

from timiniprint.devices import PrinterCatalog
from timiniprint.printing.builder import PrintJobBuilder
from timiniprint.printing.document_renderer import DocumentRenderer, RenderDocument
from timiniprint.printing.settings import PrintSettings
from timiniprint.protocol import ImageEncoding
from timiniprint.raster import PixelFormat
from timiniprint.rendering.converters.pdf import PdfConverter
from timiniprint.rendering.formats import mm_to_px


@pytest.mark.parametrize("model,encoding,mode", [
    ("v5x", ImageEncoding.V5X_GRAY, "grayscale"),
    ("ytb01", ImageEncoding.V5C_A5, "grayscale"),
    ("v5x", ImageEncoding.V5X_DOT, "atkinson"),
    ("v5x", ImageEncoding.V5X_DOT, "bayer_4"),
])
def test_pdf_gap_preserves_processed_content_and_preview(model, encoding, mode):
    device = PrinterCatalog.load().device_from_model(model)
    width = device.profile.default_paper_preset.render_width_px
    image = Image.frombytes("L", (width, 39), Random(193).getrandbits(width * 39 * 8).to_bytes(width * 39, "little"))
    image.paste(255, (0, 35, width, 39))
    renderer = DocumentRenderer(pdf_renderer=_PdfRenderer(image))
    settings = PrintSettings(
        image_mode=mode, image_encoding_override=encoding, v5x_gamma_handle=True,
        page_gap_mm=5, trim_side_margins=False, trim_top_bottom_margins=False,
    )
    plan = renderer.plan_document(RenderDocument("spacing.pdf"), device, settings)
    pages = [renderer.print_page(plan, page, device, settings) for page in plan.pages]
    fmt = pages[0].image_pipeline.default_format
    spaced, content = (page.raster_set.require(fmt) for page in pages)
    rows = mm_to_px(settings.page_gap_mm, device.profile.dev_dpi)

    assert spaced.height == content.height + rows
    assert spaced.slice_rows(0, content.height).pixels == content.pixels
    white = 255 if fmt is PixelFormat.GRAY8 else 0
    assert set(spaced.slice_rows(content.height, rows).pixels) == {white}
    assert pages[0].source_page.image.height == spaced.height

    previews = []
    for page, rendered in zip(plan.pages, pages):
        preview = renderer.preview_page(plan, page, device, settings)
        assert (preview.raster_width, preview.raster_height) == (
            rendered.raster_set.width, rendered.raster_set.height,
        )
        with Image.open(BytesIO(preview.png)) as preview_image:
            assert preview_image.size == (preview.width, preview.height)
            previews.append(preview_image.copy())
    assert previews[0].crop((0, 0, width, content.height)).tobytes() == previews[1].tobytes()
    assert previews[0].crop((0, content.height, width, spaced.height)).getextrema() == (255, 255)


@pytest.mark.parametrize("geometry", ["label", "render_height", "raster_height"])
def test_pdf_gap_does_not_change_fixed_paper_or_shrink_content(geometry):
    device = PrinterCatalog.load().device_from_model("v5x")
    if geometry == "label":
        preset = next(p for p in device.profile.paper_presets if p.key == "v5x_tag_40x20")
        image = Image.new("L", (320, 160), 0)
    else:
        preset = replace(device.profile.default_paper_preset, **{f"{geometry}_px": 160})
        image = Image.new("L", (384, 32), 0)
    device = replace(device, profile=replace(
        device.profile, paper_presets=(preset,), default_paper_preset_key=preset.key,
    ))
    settings = PrintSettings(
        image_mode="threshold", page_gap_mm=0,
        trim_side_margins=False, trim_top_bottom_margins=False,
    )
    renderer = DocumentRenderer(pdf_renderer=_PdfRenderer(image))
    plan = renderer.plan_document(RenderDocument("fixed.pdf"), device, settings)
    reference = renderer.print_page(plan, plan.pages[0], device, settings)
    plain_preview = renderer.preview_page(plan, plan.pages[0], device, settings)
    spaced_settings = replace(settings, page_gap_mm=5)
    for page in plan.pages:
        rendered = renderer.print_page(plan, page, device, spaced_settings)
        preview = renderer.preview_page(plan, page, device, spaced_settings)
        assert rendered.raster_set == reference.raster_set
        assert preview.png == plain_preview.png
        assert (preview.raster_width, preview.raster_height) == (
            rendered.raster_set.width, rendered.raster_set.height,
        )
    assert sum(reference.raster_set.require(PixelFormat.BW1).pixels[:384]) == image.width


def test_pdf_gap_occurs_only_between_selected_pages():
    device = PrinterCatalog.load().device_from_model("v5x")
    renderer = DocumentRenderer(pdf_renderer=_PdfRenderer(Image.new("L", (384, 32), 0), 4))
    settings = PrintSettings(
        pdf_pages="2,4", page_gap_mm=5, image_mode="threshold",
        trim_side_margins=False, trim_top_bottom_margins=False,
    )
    plan = renderer.plan_document(RenderDocument("selected.pdf"), device, settings)
    assert [page.source_index for page in plan.pages] == [1, 3]
    for gap_mm in (0, 5, -1):
        current = replace(settings, page_gap_mm=gap_mm)
        pages = [renderer.print_page(plan, page, device, current) for page in plan.pages]
        assert pages[0].raster_set.height == 32 + max(0, mm_to_px(gap_mm, device.profile.dev_dpi))
        assert pages[1].raster_set.height == 32


def test_fixed_pdf_gap_does_not_change_encoded_page_jobs():
    device = PrinterCatalog.load().device_from_model("v5x")
    renderer = DocumentRenderer(pdf_renderer=_PdfRenderer(Image.new("L", (320, 160), 0)))
    settings = PrintSettings(
        paper_preset_key="v5x_tag_40x20", image_mode="threshold", page_gap_mm=0,
        trim_side_margins=False, trim_top_bottom_margins=False,
    )
    jobs = []
    with patch("timiniprint.printing.builder.os.path.isfile", return_value=True):
        for gap_mm in (0, 5):
            builder = PrintJobBuilder(device, replace(settings, page_gap_mm=gap_mm),
                                      document_renderer=renderer)
            jobs.append([page.job for page in builder.iter_page_jobs("fixed.pdf")])
    assert len(jobs[0]) == 2
    for plain, spaced in zip(*jobs):
        assert plain.payload == spaced.payload
        assert plain.steps == spaced.steps
        assert plain.wait_for_completion == spaced.wait_for_completion


def test_direct_pdf_converter_retains_explicit_pixel_gap():
    converter = PdfConverter(
        pdf_renderer=_PdfRenderer(Image.new("L", (8, 8), 0)), page_gap_px=3,
        trim_side_margins=False, trim_top_bottom_margins=False,
    )
    with converter.open("direct.pdf", width=8) as source:
        assert source.page(0).image.size == (8, 11)
        assert source.page(1).image.size == (8, 8)


class _PdfRenderer:
    def __init__(self, image, page_count=2):
        self.image = image
        self.page_count = page_count

    def open(self, _path):
        return _PdfDocument(self.image, self.page_count)


class _PdfDocument:
    def __init__(self, image, page_count):
        self.image = image
        self.page_count = page_count

    def render_page(self, _index, _scale):
        return self.image.copy()

    def close(self):
        pass
