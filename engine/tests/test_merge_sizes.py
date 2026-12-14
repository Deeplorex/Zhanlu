"""通过合并任务的预览、执行和 PDF 渲染检查页面尺寸设置。"""

import io
import tempfile
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

import _zlenv  # noqa: F401 — 先固定测试数据目录

from PIL import Image, ImageChops  # noqa: E402
from pypdf import PdfReader, PdfWriter  # noqa: E402
from pypdf.generic import NameObject, NumberObject, RectangleObject  # noqa: E402
from reportlab.pdfgen.canvas import Canvas  # noqa: E402

from zhanlu import config, jobs  # noqa: E402
from zhanlu.core import pdfops  # noqa: E402
from zhanlu.store import Store  # noqa: E402
from zhanlu.tasks import TaskContext  # noqa: E402


POINTS_PER_MM = 72 / 25.4
LINK_URI = "https://example.invalid/merge-regression"


def make_pdf(path, pages):
    """生成可提取文字，并让页框裁剪和几何变换在渲染中可见。"""
    writer = PdfWriter()
    for width, height, label, crop, rotation, unit in pages:
        buffer = io.BytesIO()
        drawing = Canvas(buffer, pagesize=(width, height))
        visible = crop or (0, 0, width, height)
        x0, y0, x1, y1 = visible
        # 红色在原可见页框外，生成目标页的留白时不应重新显露。
        if crop:
            drawing.setFillColorRGB(1, 0, 0)
            drawing.rect(0, 0, width, height, fill=1, stroke=0)
        drawing.setFillColorRGB(0, 0.7, 0)
        drawing.rect(x0, y0, x1 - x0, y1 - y0, fill=1, stroke=0)
        drawing.setFillColorRGB(0, 0, 0)
        drawing.drawString(x0 + 20, y0 + 30, label)
        drawing.linkURL(LINK_URI, (x0 + 20, y0 + 25, x0 + 110, y0 + 46))
        drawing.showPage()
        drawing.save()
        page = PdfReader(buffer).pages[0]
        if crop:
            page.cropbox = RectangleObject(crop)
        if rotation:
            page.rotate(rotation)
        if unit != 1:
            page[NameObject("/UserUnit")] = NumberObject(unit)
        writer.add_page(page)
    with path.open("wb") as stream:
        writer.write(stream)
    return path


class TestMergeSizes(unittest.TestCase):
    def setUp(self):
        root = Path(self.enterContext(tempfile.TemporaryDirectory(prefix="merge-sizes-")))
        self.output = root / "output"
        self.enterContext(patch.object(config, "TEMP_DIR", root / "task"))
        self.enterContext(patch.object(config, "REGISTRY_FILE", root / "registry.json"))
        store = Store()
        self.enterContext(patch.object(jobs, "store", store))

        self.book = make_pdf(root / "book.pdf", [
            (600, 900, "book large", None, 0, 1),
            (360, 460, "book rotated", (20, 40, 220, 340), 90, 2),
        ])
        self.invoice = make_pdf(root / "invoice.pdf", [
            (144, 216, "invoice small", None, 0, 1),
            # 同一纸张经不同导出器处理时，页框可能略有小数差异。
            (144.4, 215.7, "invoice rounded", None, 0, 1),
        ])
        self.originals = {path: path.read_bytes() for path in (self.book, self.invoice)}
        self.book_id = store.add_path(self.book)["id"]
        self.invoice_id = store.add_path(self.invoice)["id"]
        self.params = {
            "items": [{"id": self.book_id}, {"id": self.invoice_id}],
            "name": "merged.pdf",
            "dir": str(self.output),
        }

    @staticmethod
    def context():
        return TaskContext({"id": "merge-sizes", "outputs": [], "cancel": threading.Event()})

    def merge(self, **settings):
        params = {**self.params, **settings}
        preview = jobs.preview_merge(params)
        self.assertTrue(preview["ok"], preview)
        entry = jobs.run_merge(params, self.context())["file"]
        self.assertEqual(preview["outputs"][0]["pages"], entry["pages"])
        self.assertEqual(preview["outputs"][0]["name"], entry["name"])
        for path, original in self.originals.items():
            self.assertEqual(path.read_bytes(), original, path.name)
        return preview, Path(entry["path"])

    def assert_page_sizes(self, path, expected_mm):
        pages = PdfReader(path).pages
        self.assertEqual(len(pages), len(expected_mm))
        for page, expected in zip(pages, expected_mm):
            with self.subTest(expected=expected):
                for box in (page.mediabox, page.cropbox):
                    self.assertAlmostEqual(float(box.width) * page.user_unit / POINTS_PER_MM, expected[0], delta=0.02)
                    self.assertAlmostEqual(float(box.height) * page.user_unit / POINTS_PER_MM, expected[1], delta=0.02)
                self.assertEqual(page.rotation % 360, 0)

    def assert_text_order(self, path, labels):
        self.assertEqual([page.extract_text().strip() for page in PdfReader(path).pages], labels)

    def test_default_and_explicit_original_preserve_page_boxes(self):
        variants = ({}, {"page_size": "original", "orientation": "landscape",
                         "scale_mode": "invalid-hidden-value", "width_mm": -1, "height_mm": None})
        inputs = [page for source in (self.book, self.invoice) for page in PdfReader(source).pages]
        for settings in variants:
            with self.subTest(settings=settings):
                preview, output = self.merge(**settings)
                self.assertEqual(preview["size_count"], 3)
                self.assertIsNone(preview["target_mm"])
                self.assertTrue(preview["mixed_orientation"])
                result = PdfReader(output).pages
                self.assertEqual(len(result), len(inputs))
                for page, source in zip(result, inputs):
                    self.assertEqual(tuple(page.mediabox), tuple(source.mediabox))
                    self.assertEqual(tuple(page.cropbox), tuple(source.cropbox))
                    self.assertEqual(page.rotation, source.rotation)
                    self.assertEqual(page.user_unit, source.user_unit)
                self.assert_text_order(output, ["book large", "book rotated", "invoice small", "invoice rounded"])

    def test_a4_auto_keeps_each_selected_page_orientation(self):
        preview, output = self.merge(page_size="a4", items=[
            {"id": self.book_id, "pages": "2,1"},
            {"id": self.invoice_id, "pages": "2"},
        ])
        self.assertEqual(preview["size_count"], 3)
        self.assertEqual(preview["target_mm"], [297, 210])
        self.assertTrue(preview["mixed_orientation"])
        self.assert_page_sizes(output, [(297, 210), (210, 297), (210, 297)])
        self.assert_text_order(output, ["book rotated", "book large", "invoice rounded"])

    def test_first_uses_visible_size_of_first_selected_page_after_reorder(self):
        # 分别以发票和资料的第 2 页为首张输出。
        # 资料页旋转后的 CropBox 是 300 × 200 用户单位，UserUnit=2 后为 600 × 400 pt。
        preview, output = self.merge(page_size="first", items=[
            {"id": self.invoice_id, "pages": "2"},
            {"id": self.book_id, "pages": "2"},
        ])
        invoice_mm = (144.4 / POINTS_PER_MM, 215.7 / POINTS_PER_MM)
        self.assertEqual(preview["size_count"], 2)
        self.assertEqual(preview["target_mm"], [round(n, 1) for n in invoice_mm])
        self.assertFalse(preview["mixed_orientation"])
        self.assert_page_sizes(output, [invoice_mm, invoice_mm])
        self.assert_text_order(output, ["invoice rounded", "book rotated"])

        preview, output = self.merge(page_size="first", items=[
            {"id": self.book_id, "pages": "2"},
            {"id": self.invoice_id, "pages": "2"},
        ])
        rotated_mm = (600 / POINTS_PER_MM, 400 / POINTS_PER_MM)
        self.assertEqual(preview["target_mm"], [round(n, 1) for n in rotated_mm])
        self.assertFalse(preview["mixed_orientation"])
        self.assert_page_sizes(output, [rotated_mm, rotated_mm])
        self.assert_text_order(output, ["book rotated", "invoice rounded"])

    def test_custom_decimal_dimensions_and_explicit_orientation(self):
        for orientation, expected in (("auto", (250.3, 180.5)), ("portrait", (180.5, 250.3))):
            with self.subTest(orientation=orientation):
                preview, output = self.merge(page_size="custom", orientation=orientation,
                                             width_mm=250.3, height_mm=180.5)
                self.assertEqual(preview["target_mm"], list(expected))
                self.assertFalse(preview["mixed_orientation"])
                self.assert_page_sizes(output, [expected] * 4)

    def test_a3_shrink_leaves_small_content_at_original_scale_and_centers_it(self):
        preview, output = self.merge(page_size="a3", orientation="landscape", scale_mode="shrink", items=[
            {"id": self.invoice_id, "pages": "1"},
            {"id": self.book_id, "pages": "1"},
        ])
        self.assertEqual(preview["target_mm"], [420, 297])
        self.assertFalse(preview["mixed_orientation"])
        self.assert_page_sizes(output, [(420, 297), (420, 297)])
        with Image.open(io.BytesIO(pdfops.thumb(output, 1, dpi=72))) as raster:
            rgb = raster.convert("RGB")
            bounds = ImageChops.difference(rgb, Image.new("RGB", rgb.size, "white")).getbbox()
        self.assertIsNotNone(bounds)
        x0, y0, x1, y1 = bounds
        self.assertAlmostEqual(x1 - x0, 144, delta=2)
        self.assertAlmostEqual(y1 - y0, 216, delta=2)
        self.assertAlmostEqual(x0 + x1, 420 * POINTS_PER_MM, delta=2)
        self.assertAlmostEqual(y0 + y1, 297 * POINTS_PER_MM, delta=2)

    def test_fit_rotated_crop_keeps_link_and_centers_visible_content(self):
        preview, output = self.merge(page_size="a4", orientation="portrait", scale_mode="fit", items=[
            {"id": self.book_id, "pages": "2"},
            {"id": self.book_id, "pages": "2"},
        ])
        self.assertEqual(preview["size_count"], 1)
        self.assert_page_sizes(output, [(210, 297)] * 2)
        self.assert_text_order(output, ["book rotated"] * 2)

        fitted_width = 210 * POINTS_PER_MM
        page_height = 297 * POINTS_PER_MM
        fitted_height = fitted_width * 200 / 300
        height_margin = (page_height - fitted_height) / 2
        images = [pdfops.thumb(output, index, dpi=72) for index in (1, 2)]
        self.assertEqual(images[0], images[1], "同一源页重复选择时不应累计变换")
        with Image.open(io.BytesIO(images[0])) as raster:
            rgb = raster.convert("RGB")
            self.assertEqual(rgb.getpixel((int(fitted_width / 2), 20)), (255, 255, 255))
            self.assertEqual(rgb.getpixel((int(fitted_width / 2), int(page_height) - 20)), (255, 255, 255))
            red, green, blue = rgb.getpixel((10, int(page_height / 2)))
            self.assertGreater(green, red + blue)
            bounds = ImageChops.difference(rgb, Image.new("RGB", rgb.size, "white")).getbbox()
        self.assertIsNotNone(bounds)
        for actual, expected in zip(bounds, (0, height_margin, fitted_width, page_height - height_margin)):
            self.assertAlmostEqual(actual, expected, delta=2)

        # /Rotate 90 将原页从 CropBox 起算的 (x,y) 映射到 (y,200-x)。
        scale = fitted_width / 300
        expected_link = (25 * scale, height_margin + 90 * scale,
                         46 * scale, height_margin + 180 * scale)
        for page in PdfReader(output).pages:
            [ref] = page["/Annots"]
            link = ref.get_object()
            self.assertEqual(link["/Subtype"], "/Link")
            self.assertEqual(link["/A"]["/URI"], LINK_URI)
            self.assertEqual(len(link["/Rect"]), 4)
            for actual, expected in zip(link["/Rect"], expected_link):
                self.assertAlmostEqual(float(actual), expected, delta=0.02)

    def test_invalid_size_options_fail_preview_and_run_before_delivery(self):
        invalid = [
            {"page_size": "letter"},
            {"page_size": "a4", "orientation": "diagonal"},
            {"page_size": "a3", "scale_mode": "stretch"},
            {"page_size": "custom", "width_mm": 210},
            {"page_size": "custom", "width_mm": 9.99, "height_mm": 297},
            {"page_size": "custom", "width_mm": 210, "height_mm": 5080.01},
            {"page_size": "custom", "width_mm": True, "height_mm": 297},
            {"page_size": "custom", "width_mm": float("nan"), "height_mm": 297},
            {"page_size": "custom", "width_mm": 210, "height_mm": float("inf")},
        ]
        for settings in invalid:
            with self.subTest(settings=settings):
                params = {**self.params, **settings}
                with self.assertRaises(pdfops.OpError):
                    jobs.preview_merge(params)
                with self.assertRaises(pdfops.OpError):
                    jobs.run_merge(params, self.context())
        self.assertFalse(list(self.output.glob("*.pdf")))

    def test_custom_bounds_are_inclusive(self):
        preview, output = self.merge(page_size="custom", width_mm=10, height_mm=5080)
        self.assertEqual(preview["target_mm"], [10, 5080])
        self.assert_page_sizes(output, [(10, 5080)] * 4)
