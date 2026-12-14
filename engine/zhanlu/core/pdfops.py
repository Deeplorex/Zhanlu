"""PDF 核心操作：信息/拆分/合并/页面管理/文本/目录/图片/渲染/加密。

约定：所有页面规格（pages spec）均为 1-based 字符串，如 "1-3,5,8-"。
所有页面操作都是非破坏性的——输出写入新文件，返回新路径。
"""

from __future__ import annotations

import math
import re
from collections.abc import Callable, Iterator
from copy import copy
from dataclasses import dataclass
from pathlib import Path
from typing import BinaryIO

from pypdf import PageObject, PdfReader, PdfWriter, Transformation
from pypdf.errors import PdfReadError
from pypdf.generic import (
    ArrayObject, DecodedStreamObject, DictionaryObject, FloatObject, IndirectObject,
    NameObject, NullObject, RectangleObject, StreamObject,
)

try:  # 渲染能力（PDF→图片 / OCR 前置），缺失时优雅降级
    import pypdfium2 as pdfium
    HAS_PDFIUM = True
except ImportError:
    pdfium = None
    HAS_PDFIUM = False

try:
    import cryptography  # noqa: F401
    HAS_CRYPTO = True
except ImportError:
    HAS_CRYPTO = False


class OpError(Exception):
    """带用户可读信息的操作错误。"""


# ---------- 页码规格 ----------

# 区间连字符：半角连字符，以及输入法常见的几种横线（‐‑‒–—、−、－）。
# 应用自己展示的页范围用「–」，用户照着输入或用中文输入法键入时不应被判为无法识别。
_RANGE_DASH = r"[-\u2010-\u2014\u2212\uff0d]"


def parse_pages(spec: str | None, total: int) -> list[int] | None:
    """'1-3,5,8-' → [0,1,2,4,7,...]（0-based，保持给定顺序，去重）。None/空 → None 表示全部。"""
    if spec is None or not str(spec).strip():
        return None
    out: list[int] = []
    seen: set[int] = set()
    for token in re.split(r"[,，;；]", str(spec)):
        token = token.strip()
        if not token:
            continue
        m = re.fullmatch(rf"(\d+)\s*{_RANGE_DASH}\s*(\d*)", token)
        if m:
            start = int(m.group(1))
            end = int(m.group(2)) if m.group(2) else total
            if start < 1 or end > total or start > end:
                raise OpError(f"页码范围无效: {token}（文档共 {total} 页）")
            rng = range(start - 1, end)
        elif token.isdigit():
            n = int(token)
            if n < 1 or n > total:
                raise OpError(f"页码超出范围: {token}（文档共 {total} 页）")
            rng = [n - 1]
        else:
            raise OpError(f"无法识别的页码: {token}")
        for i in rng:
            if i not in seen:
                seen.add(i)
                out.append(i)
    return out or None


def split_groups(spec: str) -> list[list[int]]:
    """拆分用：'1-20,21-40,41' → [[0..19],[20..39],[40]]（1-based 输入 → 0-based 组）。"""
    groups: list[list[int]] = []
    for token in re.split(r"[,，;；\n]", spec or ""):
        token = token.strip()
        if not token:
            continue
        m = re.fullmatch(r"(\d+)\s*-\s*(\d+)", token)
        if m:
            a, b = int(m.group(1)), int(m.group(2))
            if a < 1 or a > b:
                raise OpError(f"拆分范围无效: {token}")
            groups.append(list(range(a - 1, b)))
        elif token.isdigit():
            groups.append([int(token) - 1])
        else:
            raise OpError(f"无法识别的拆分段: {token}")
    if not groups:
        raise OpError("请至少给出一个拆分范围")
    return groups


# ---------- 拆分计划（预览与执行共用同一来源，保证名称一致） ----------

def split_plan(total: int, mode: str, *, boundary: int = 1, every: int = 1,
               ranges: str | None = None) -> dict:
    """四种规则 → [{start,end}](1-based 闭区间) + 未导出页提示。

    预览和执行都调用这里；输出文件名由此处唯一决定。
    """
    if mode == "single":
        segs = [{"start": i, "end": i} for i in range(1, total + 1)]
    elif mode == "boundary":
        if not (isinstance(boundary, int) and 1 <= boundary < total):
            raise OpError(f"分割位置必须在 1–{total - 1} 之间")
        segs = [{"start": 1, "end": boundary}, {"start": boundary + 1, "end": total}]
    elif mode == "every":
        if not (isinstance(every, int) and 1 <= every <= total):
            raise OpError(f"每份页数必须在 1–{total} 之间")
        segs = []
        i = 1
        while i <= total:
            segs.append({"start": i, "end": min(i + every - 1, total)})
            i += every
    elif mode == "ranges":
        tokens = [t.strip() for t in re.split(r"[,，;；\n]", ranges or "") if t.strip()]
        if not tokens:
            raise OpError("请输入页码范围，例如 1-5,6-12")
        segs = []
        for token in tokens:
            m = re.fullmatch(r"(\d+)(?:\s*-\s*(\d+))?", token)
            if not m:
                raise OpError(f"无法识别的页码范围: {token}")
            a = int(m.group(1))
            b = int(m.group(2) or a)
            if a < 1 or b > total or a > b:
                raise OpError(f"页码范围无效: {token}（文档共 {total} 页）")
            segs.append({"start": a, "end": b})
        covered: set[int] = set()
        for seg in segs:
            overlap = covered & set(range(seg["start"], seg["end"] + 1))
            if overlap:
                raise OpError(f"范围重叠：第 {min(overlap)} 页被多次导出")
            covered |= set(range(seg["start"], seg["end"] + 1))
    else:
        raise OpError(f"未知拆分方式: {mode}")

    skipped = sorted(set(range(1, total + 1)) - covered) if mode == "ranges" else []
    names = [split_output_name(seg["start"], seg["end"], i, len(segs))
             for i, seg in enumerate(segs, 1)]
    return {"segments": segs, "names": names, "skipped": skipped}


def split_output_name(start: int, end: int, index: int, count: int) -> str:
    if start == end:
        return f"p{start:03d}.pdf"
    return f"{index:02d}-p{start:03d}-p{end:03d}.pdf"


# ---------- 基础 ----------

def _reader(path: Path | BinaryIO, password: str | None = None) -> PdfReader:
    source = str(path) if isinstance(path, Path) else path
    reader = PdfReader(source, password=password) if password else PdfReader(source)
    if reader.is_encrypted and password is None:
        # 有些加密 PDF 空密码即可读
        try:
            if not reader.decrypt(""):
                raise OpError("文档已加密，请先提供密码")
        except OpError:
            raise
        except Exception as exc:  # noqa: BLE001
            raise OpError(f"文档已加密，无法打开: {exc}") from exc
    return reader


def info(path: Path, password: str | None = None) -> dict:
    reader = _reader(path, password)
    meta = {}
    for key in ("title", "author", "subject", "creator", "producer"):
        v = (reader.metadata or {}).get(f"/{key}")
        if v:
            meta[key] = str(v)
    first = reader.pages[0]
    box = first.mediabox
    return {
        "pages": len(reader.pages),
        "encrypted": bool(reader.is_encrypted),
        "meta": meta,
        "width_pt": round(float(box.width), 1),
        "height_pt": round(float(box.height), 1),
    }


def _write_pages(src: Path, indices: list[int], out: Path, password: str | None = None,
                 import_outline: bool = True) -> Path:
    reader = _reader(src, password)
    total = len(reader.pages)
    indices = [i if i >= 0 else total + i for i in indices]
    writer = PdfWriter()
    if import_outline and len(indices) > 1:
        try:
            writer.append(reader, pages=list(indices), import_outline=True)
        except Exception:  # noqa: BLE001 — 大纲导入失败时退回纯页面复制
            writer = PdfWriter()
            for i in indices:
                writer.add_page(reader.pages[i])
    else:
        for i in indices:
            writer.add_page(reader.pages[i])
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:
        writer.write(f)
    return out


def _all_indices(path: Path, password: str | None = None) -> list[int]:
    return list(range(len(_reader(path, password).pages)))


# ---------- 拆分 / 合并 ----------

_PT_PER_MM = 72 / 25.4
_MERGE_PAPER = {"a4": (210.0, 297.0), "a3": (297.0, 420.0)}
_PAGE_ROTATION = {
    0: (1, 0, 0, 1),
    90: (0, -1, 1, 0),
    180: (-1, 0, 0, -1),
    270: (0, 1, -1, 0),
}


@dataclass(frozen=True)
class MergeLayout:
    page_size: str = "original"
    orientation: str = "auto"
    scale_mode: str = "fit"
    custom_mm: tuple[float, float] | None = None

    def target(self, source: tuple[float, float], first: tuple[float, float]) -> tuple[float, float]:
        """确定输出页可见尺寸（pt），自动方向仅对标准纸张逐页跟随。"""
        if self.page_size == "original":
            return source
        if self.page_size == "first":
            width, height = first
        else:
            size_mm = self.custom_mm if self.page_size == "custom" else _MERGE_PAPER[self.page_size]
            assert size_mm is not None
            width, height = (value * _PT_PER_MM for value in size_mm)
        if self.orientation == "portrait":
            return min(width, height), max(width, height)
        if self.orientation == "landscape":
            return max(width, height), min(width, height)
        if self.page_size in _MERGE_PAPER and source[0] > source[1]:
            return height, width
        return width, height


def merge_layout(params: dict) -> MergeLayout:
    page_size = params.get("page_size", "original")
    if page_size not in ("original", "a4", "a3", "first", "custom"):
        raise OpError("请选择有效的页面尺寸")
    if page_size == "original":
        return MergeLayout()
    orientation = params.get("orientation", "auto")
    if orientation not in ("auto", "portrait", "landscape"):
        raise OpError("请选择有效的页面方向")
    scale_mode = params.get("scale_mode", "fit")
    if scale_mode not in ("fit", "shrink"):
        raise OpError("请选择有效的内容缩放方式")
    custom_mm = None
    if page_size == "custom":
        width, height = params.get("width_mm"), params.get("height_mm")
        if not all(type(n) in (int, float) and 10 <= n <= 5080 for n in (width, height)):
            raise OpError("自定义页面宽度和高度均须为 10–5080 mm 的数字")
        custom_mm = (float(width), float(height))
    return MergeLayout(page_size, orientation, scale_mode, custom_mm)


@dataclass(frozen=True)
class _MergePageGeometry:
    clip: tuple[float, float, float, float]
    rotation: int
    unit: float

    @property
    def size(self) -> tuple[float, float]:
        x0, y0, x1, y1 = self.clip
        width, height = (x1 - x0) * self.unit, (y1 - y0) * self.unit
        return (height, width) if self.rotation % 180 else (width, height)


def _merge_page_geometry(page: PageObject) -> _MergePageGeometry:
    # 阅读器显示 MediaBox 与 CropBox 的交集，随后应用 /Rotate 和 /UserUnit。
    media, crop = page.mediabox, page.cropbox
    x0 = max(min(media.left, media.right), min(crop.left, crop.right))
    y0 = max(min(media.bottom, media.top), min(crop.bottom, crop.top))
    x1 = min(max(media.left, media.right), max(crop.left, crop.right))
    y1 = min(max(media.bottom, media.top), max(crop.bottom, crop.top))
    rotation = page.rotation % 360
    unit = float(page["/UserUnit"]) if "/UserUnit" in page else 1.0
    geometry = _MergePageGeometry((float(x0), float(y0), float(x1), float(y1)), rotation, unit)
    if rotation not in _PAGE_ROTATION or unit <= 0 or not all(
        math.isfinite(length) and length > 0 for length in geometry.size
    ):
        raise OpError("PDF 包含无法识别的页面尺寸或旋转角度")
    return geometry


def _merge_selected_sizes(parts: list[dict]) -> Iterator[tuple[float, float]]:
    for part in parts:
        path = Path(part["path"])
        try:
            with path.open("rb") as stream:
                reader = _reader(stream, part.get("password"))
                total = len(reader.pages)
                indices = parse_pages(part.get("pages"), total)
                for index in indices if indices is not None else range(total):
                    yield _merge_page_geometry(reader.pages[index]).size
        except (OSError, PdfReadError) as exc:
            name = (part.get("entry") or {}).get("name", path.name)
            raise OpError(f"无法读取 PDF 页面尺寸：{name}") from exc


def merge_size_preview(parts: list[dict], layout: MergeLayout) -> dict:
    source_sizes = list(_merge_selected_sizes(parts))
    first = source_sizes[0]
    # 1 pt 内的同方向尺寸视为同类，避免同一规格因 PDF 导出精度不同而被重复计数。
    groups: dict[tuple[int, int, bool], tuple[float, float]] = {}
    for width, height in sorted(set(source_sizes)):
        x, y, wide = math.floor(width), math.floor(height), width > height
        nearby = ((x + dx, y + dy, wide) for dx in (-1, 0, 1) for dy in (-1, 0, 1))
        if not any(abs(groups[key][0] - width) <= 1 and abs(groups[key][1] - height) <= 1
                   for key in nearby if key in groups):
            groups[x, y, wide] = (width, height)
    output_sizes = [layout.target(size, first) for size in source_sizes]
    return {
        "size_count": len(groups),
        "target_mm": (None if layout.page_size == "original" else
                      [round(dim / _PT_PER_MM, 1) for dim in output_sizes[0]]),
        "mixed_orientation": (any(w > h for w, h in output_sizes) and
                              any(h > w for w, h in output_sizes)),
    }


def _transformed_rect(transform: Transformation, box) -> RectangleObject:
    # 两个对角点足够处理平移、等比缩放以及 90 度整数倍旋转。
    x0, y0 = transform.apply_on((float(box[0]), float(box[1])))
    x1, y1 = transform.apply_on((float(box[2]), float(box[3])))
    return RectangleObject((min(x0, x1), min(y0, y1), max(x0, x1), max(y0, y1)))


def _layout_merge_page(writer: PdfWriter, page: PageObject, source: _MergePageGeometry,
                       target: tuple[float, float], scale_mode: str) -> Transformation:
    # PDF 默认坐标上限为 14400 pt，超幅的「以第一页为准」通过 /UserUnit 保持实际尺寸。
    out_unit = max(1.0, max(target) / 14400)
    width, height = (dim / out_unit for dim in target)
    source_width, source_height = source.size
    scale = min(target[0] / source_width, target[1] / source_height)
    if scale_mode == "shrink":
        scale = min(1.0, scale)
    a, b, c, d = _PAGE_ROTATION[source.rotation]
    factor = scale * source.unit / out_unit
    transform = Transformation((a * factor, b * factor, c * factor, d * factor, 0, 0))
    drawn = _transformed_rect(transform, source.clip)
    transform = transform.translate((width - float(drawn.width)) / 2 - float(drawn.left),
                                    (height - float(drawn.height)) / 2 - float(drawn.bottom))
    content = page.get("/Contents")
    if content is not None and not isinstance(resolved := content.get_object(), NullObject):
        # 给原内容加坐标变换和可见区域裁切。保留原字形、图像和矢量流，也不改写共用的内容对象。
        def stream(data: bytes):
            obj = DecodedStreamObject()
            obj.set_data(data)
            return writer._add_object(obj)

        x0, y0, x1, y1 = source.clip
        matrix = " ".join(f"{n:.12f}" for n in transform.ctm)
        clip = " ".join(f"{n:.12f}" for n in (x0, y0, x1 - x0, y1 - y0))
        original_streams = list(resolved) if isinstance(resolved, ArrayObject) else [content]
        page[NameObject("/Contents")] = ArrayObject([
            stream(f"q\n{matrix} cm\n{clip} re W n\n".encode("ascii")),
            *original_streams, stream(b"\nQ\n"),
        ])
    page.rotation = 0
    for key in ("/MediaBox", "/CropBox", "/BleedBox", "/TrimBox", "/ArtBox"):
        if key in page or key in ("/MediaBox", "/CropBox"):
            page[NameObject(key)] = RectangleObject((0, 0, width, height))
    if out_unit > 1:
        page[NameObject("/UserUnit")] = FloatObject(out_unit)
        if writer.pdf_header < "%PDF-1.6":
            writer.pdf_header = "%PDF-1.6"
    else:
        page.pop("/UserUnit", None)
    _layout_merge_annotations(writer, page, transform, source.rotation)
    return transform


def _layout_merge_annotations(writer: PdfWriter, page: PageObject, transform: Transformation,
                              rotation: int) -> None:
    def points(values: ArrayObject) -> ArrayObject:
        return ArrayObject(FloatObject(v) for i in range(0, len(values), 2)
                           for v in transform.apply_on((float(values[i]), float(values[i + 1]))))

    for ref in page.annotations or ():
        ann = ref.get_object()
        if not isinstance(ann, DictionaryObject):
            continue
        rect = ann.get("/Rect")
        if rect is not None and _is_number_array(rect := rect.get_object()) and len(rect) == 4:
            ann[NameObject("/Rect")] = _transformed_rect(transform, rect)
        for key in ("/QuadPoints", "/L", "/CL", "/Vertices"):
            values = ann.get(key)
            if values is not None and _is_number_array(values := values.get_object()) and len(values) % 2 == 0:
                ann[NameObject(key)] = points(values)
        ink = ann.get("/InkList")
        if ink is not None and isinstance(ink := ink.get_object(), ArrayObject):
            strokes = [stroke.get_object() for stroke in ink]
            if all(_is_number_array(stroke) and len(stroke) % 2 == 0 for stroke in strokes):
                ann[NameObject("/InkList")] = ArrayObject(points(stroke) for stroke in strokes)
        flags = ann.get("/F")
        no_rotate = flags is not None and isinstance(flags := flags.get_object(), int) and flags & 16
        if rotation and not no_rotate and "/AP" in ann:
            a, b, c, d = _PAGE_ROTATION[rotation]
            _rotate_merge_appearance(writer, ann, Transformation((a, b, c, d, 0, 0)))


def _is_number_array(values) -> bool:
    return isinstance(values, ArrayObject) and all(
        isinstance(value, (int, float)) and math.isfinite(value) for value in values
    )


def _rotate_merge_appearance(writer: PdfWriter, ann: DictionaryObject, rotation: Transformation) -> None:
    def rotated(value):
        obj = value.get_object()
        if not isinstance(obj, StreamObject):
            return value
        current = obj.get("/Matrix")
        if current is None:
            matrix = rotation
        elif _is_number_array(current := current.get_object()) and len(current) == 6:
            matrix = Transformation(tuple(float(n) for n in current)).transform(rotation)
        else:
            return value
        # 外观流可能被多页共用，仅对当前页接入旋转后的副本。
        stream = copy(obj)
        stream.indirect_reference = None
        stream[NameObject("/Matrix")] = ArrayObject(FloatObject(n) for n in matrix.ctm)
        return writer._add_object(stream)

    appearances = ann["/AP"]
    if isinstance(appearances, DictionaryObject):
        adjusted = DictionaryObject()
        for key, value in appearances.items():
            states = value.get_object()
            if isinstance(states, DictionaryObject) and not isinstance(states, StreamObject):
                adjusted[key] = DictionaryObject({k: rotated(v) for k, v in states.items()})
            else:
                adjusted[key] = rotated(value)
        ann[NameObject("/AP")] = adjusted


def _merge_local_destinations(writer: PdfWriter) -> Iterator[ArrayObject]:
    def destination(obj):
        if not isinstance(obj, DictionaryObject):
            return None
        if "/Dest" in obj:
            return obj["/Dest"]
        action = obj.get("/A")
        if action is not None and isinstance(action := action.get_object(), DictionaryObject):
            if action.get("/S") == "/GoTo" and "/D" in action:
                return action["/D"]
        return None

    for page in writer.pages:
        for annotation in page.annotations or ():
            target = destination(annotation.get_object())
            if isinstance(target, ArrayObject):
                yield target
    root = writer.root_object
    if "/Names" in root and "/Dests" in root["/Names"]:
        for ref in writer.get_named_dest_root()[1::2]:
            target = ref.get_object()
            if isinstance(target, ArrayObject):
                yield target
    outline = root.get("/Outlines")
    pending = [outline] if outline is not None else []
    seen: set[int] = set()
    while pending:
        obj = pending.pop().get_object()
        if not isinstance(obj, DictionaryObject) or id(obj) in seen:
            continue
        seen.add(id(obj))
        target = destination(obj)
        if isinstance(target, ArrayObject):
            yield target
        pending.extend(obj[key] for key in ("/First", "/Next") if key in obj)


def _transform_merge_destinations(writer: PdfWriter, transforms: dict) -> None:
    def mapped(value, factor: float, offset: float):
        return FloatObject(float(value) * factor + offset) if isinstance(value, (int, float)) else value

    seen: set[int] = set()
    for dest in _merge_local_destinations(writer):
        if id(dest) in seen or len(dest) < 2 or not isinstance(dest[0], IndirectObject):
            continue
        transform = transforms.get(dest[0])
        if transform is None:
            continue
        seen.add(id(dest))
        a, b, c, d, e, f = transform.ctm
        mode = dest[1]
        if mode == "/XYZ" and len(dest) >= 4:
            x, y = dest[2:4]
            dest[2:4] = (mapped(x, a, e), mapped(y, d, f)) if a else (mapped(y, c, e), mapped(x, b, f))
        elif mode in ("/FitH", "/FitBH", "/FitV", "/FitBV") and len(dest) >= 3:
            if mode.endswith("H"):
                dest[2] = mapped(dest[2], d, f) if a else mapped(dest[2], c, e)
            else:
                dest[2] = mapped(dest[2], a, e) if a else mapped(dest[2], b, f)
            if not a:
                dest[1] = NameObject(mode[:-1] + ("V" if mode.endswith("H") else "H"))
        elif mode == "/FitR" and len(dest) >= 6 and _is_number_array(ArrayObject(dest[2:6])):
            dest[2:6] = _transformed_rect(transform, dest[2:6])


def merge(parts: list[dict], out: Path, *, layout: MergeLayout = MergeLayout(),
          check: Callable[[], None] | None = None) -> Path:
    """parts: [{path, pages?: '1-3', password?: str}] → 合并输出。"""
    writer = PdfWriter()
    for part in parts:
        if check:
            check()
        p = Path(part["path"])
        reader = _reader(p, part.get("password"))
        total = len(reader.pages)
        idx = parse_pages(part.get("pages"), total)
        if idx is None:
            idx = list(range(total))
        before = len(writer.pages)
        try:
            writer.append(reader, pages=idx, import_outline=True)
        except Exception:  # noqa: BLE001
            # append() 可在复制页面后因大纲等附加数据失败，补齐缺少的页即可。
            for i in idx[len(writer.pages) - before:]:
                writer.add_page(reader.pages[i])
    if layout.page_size != "original":
        first = _merge_page_geometry(writer.pages[0]).size
        transforms = {}
        for page in writer.pages:
            if check:
                check()
            source = _merge_page_geometry(page)
            transforms[page.indirect_reference] = _layout_merge_page(
                writer, page, source, layout.target(source.size, first), layout.scale_mode)
        _transform_merge_destinations(writer, transforms)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:
        writer.write(f)
    return out


def split(path: Path, out_dir: Path, mode: str, *, boundary: int = 1, every: int = 1,
          ranges: str | None = None, size_mb: float = 5.0, stem: str | None = None,
          password: str | None = None) -> list[Path]:
    reader = _reader(path, password)
    total = len(reader.pages)
    stem = stem or Path(path).stem

    if mode == "size":  # 历史保留：按大小分组
        per_page = max(1.0, Path(path).stat().st_size / max(1, total)) / (1024 * 1024)
        chunk = max(1, int(size_mb / per_page))
        groups = [list(range(i, min(i + chunk, total))) for i in range(0, total, chunk)]
    else:
        plan = split_plan(total, mode, boundary=boundary, every=every, ranges=ranges)
        groups = [list(range(seg["start"] - 1, seg["end"])) for seg in plan["segments"]]

    outs: list[Path] = []
    for gi, indices in enumerate(groups, 1):
        out = out_dir / f"{stem}-{gi:02d}-{indices[0] + 1:03d}-{indices[-1] + 1:03d}.pdf"
        _write_pages(path, indices, out, password)
        outs.append(out)
    return outs


# ---------- 页面整理（插入 / 复制 / 移动 / 旋转 / 删除，一个计划一次成文） ----------

# PDF 用户单元上限 14400 pt（200 英寸）；空白页尺寸取整到 0.1 pt
_BLANK_MIN_PT = 1.0
_BLANK_MAX_PT = 14400.0


def _plan_rotate(item: dict) -> int:
    """待应用旋转：90 的倍数，归一到 0/90/180/270。"""
    try:
        rot = int(item.get("rotate") or 0)
    except (TypeError, ValueError) as exc:
        raise OpError("旋转角度必须是 90 的倍数") from exc
    if rot % 90 or not (-360 < rot < 360):
        raise OpError("旋转角度必须是 90 的倍数")
    return rot % 360


def organize_plan_check(total: int, plan: list[dict]) -> dict:
    """校验页面计划并给出摘要；非法时抛 OpError。预览与生成共用。

    plan 每项三选一（位置即数组顺序，同一源页可出现多次＝副本）：
      {page, rotate}                        目标文档第 page 页（1-based；既有格式）
      {file, page, rotate}                  已登记导入 PDF（文件 id）的第 page 页
      {blank: true, width, height, rotate}  空白页，尺寸单位 pt
    导入源的页号、可读性与提取权限不在本函数范围内（见 organize_resolve）。
    """
    if not isinstance(plan, list) or not plan:
        raise OpError("至少保留一页")
    seen: set[int] = set()
    rotations: list[tuple[int, int]] = []  # (新文档中的位置 1-based, 角度)
    imported = blanks = copies = 0
    for pos, item in enumerate(plan, 1):
        if not isinstance(item, dict):
            raise OpError("页面计划无效")
        rot = _plan_rotate(item)
        if rot:
            rotations.append((pos, rot))
        if item.get("blank") is True:
            for key in ("width", "height"):
                try:
                    value = float(item.get(key))
                except (TypeError, ValueError) as exc:
                    raise OpError("空白页尺寸无效") from exc
                if not (_BLANK_MIN_PT <= value <= _BLANK_MAX_PT):
                    raise OpError(f"空白页尺寸需在 {_BLANK_MIN_PT:g}–{_BLANK_MAX_PT:g} pt 之间")
            blanks += 1
            continue
        page = item.get("page")
        if not isinstance(page, int) or isinstance(page, bool) or page < 1:
            raise OpError("页面计划无效：页码必须是正整数")
        if item.get("file"):
            imported += 1
            continue
        if page > total:
            raise OpError(f"页面计划无效：第 {page} 页超出范围（文档共 {total} 页）")
        if page in seen:
            copies += 1
        seen.add(page)
    dropped = sorted(set(range(1, total + 1)) - seen)
    return {"count": len(plan), "rotations": rotations, "dropped": dropped,
            "imported": imported, "blanks": blanks, "copies": copies}


def require_organize_permission(path: Path, password: str | None = None) -> None:
    """受保护文档未允许修改或组装时不执行页面整理。"""
    from pypdf.constants import UserAccessPermissions

    reader = _reader(path, password)
    permissions = reader.user_access_permissions
    if permissions is not None and (
        not permissions & UserAccessPermissions.MODIFY or
        not permissions & UserAccessPermissions.ASSEMBLE_DOC
    ):
        raise OpError("该 PDF 限制修改或页面整理，无法保存整理结果。")


def require_extract_permission(path: Path, password: str | None = None) -> None:
    """导入源未允许提取（复制内容）或组装时不从中取页。"""
    from pypdf.constants import UserAccessPermissions

    reader = _reader(path, password)
    permissions = reader.user_access_permissions
    if permissions is not None and (
        not permissions & UserAccessPermissions.EXTRACT or
        not permissions & UserAccessPermissions.ASSEMBLE_DOC
    ):
        raise OpError(f"{Path(path).name} 禁止提取页面，无法从中插入。")


def import_probe(path: Path) -> dict:
    """导入源可用性探测（插入弹窗就近反馈）：能打开、页数、是否允许提取。从不抛错。"""
    try:
        reader = _reader(path)
        total = len(reader.pages)
        if total < 1:
            return {"ok": False, "pages": None, "error": "该 PDF 没有页面"}
        from pypdf.constants import UserAccessPermissions

        permissions = reader.user_access_permissions
        if permissions is not None and (
            not permissions & UserAccessPermissions.EXTRACT or
            not permissions & UserAccessPermissions.ASSEMBLE_DOC
        ):
            return {"ok": False, "pages": total, "error": "该 PDF 禁止提取页面"}
        return {"ok": True, "pages": total, "error": None}
    except OpError as exc:
        return {"ok": False, "pages": None, "error": str(exc)}
    except Exception as exc:  # noqa: BLE001 — 损坏等任何读取失败都归为不可用
        return {"ok": False, "pages": None, "error": f"无法读取该 PDF（{type(exc).__name__}）"}


def organize_resolve(plan: list[dict], lookup) -> list[dict]:
    """把计划解析为可执行序列，逐项核验来源：
      目标文档页 → {"path", "index"(0-based), "rotate"}
      导入 PDF 页 → 同上，path 为导入源
      空白页     → {"blank": (width, height), "rotate"}
    lookup(file_id) -> (Path, 总页数)；导入源在此核验可读性、页号与提取权限。
    """
    totals: dict[str, int] = {}
    resolved: list[dict] = []
    for item in plan:
        rot = _plan_rotate(item)
        if item.get("blank") is True:
            resolved.append({"blank": (float(item["width"]), float(item["height"])), "rotate": rot})
            continue
        page = item.get("page")
        if item.get("file"):
            fid = str(item["file"])
            if fid not in totals:
                source_path, source_total = lookup(fid)
                require_extract_permission(source_path)
                totals[fid] = (source_path, source_total)
            source_path, source_total = totals[fid]
            if not isinstance(page, int) or not (1 <= page <= source_total):
                raise OpError(f"导入页码超出范围：第 {page} 页（该 PDF 共 {source_total} 页）")
            resolved.append({"path": source_path, "index": page - 1, "rotate": rot})
        else:
            resolved.append({"path": None, "index": page - 1, "rotate": rot})
    return resolved


def organize(path: Path, plan: list[dict], out: Path, password: str | None = None,
             imports: dict[str, Path] | None = None, progress=None, check=None) -> Path:
    """按计划生成新 PDF：复制与导入保留页面内容，再对每个实例单独应用旋转。
    imports: {文件 id: 路径}（导入源）。progress(value, detail) 与 check() 供任务层汇报进度、响应取消。
    写入前重新核验目标整理权限、导入源提取权限、页号与旋转。"""
    require_organize_permission(path, password)
    total = len(_reader(path, password).pages)
    organize_plan_check(total, plan)

    def lookup(fid: str) -> tuple[Path, int]:
        source = (imports or {}).get(fid)
        if source is None or not Path(source).exists():
            raise OpError("导入源文件已不存在，请重新选择")
        return Path(source), len(_reader(Path(source)).pages)

    steps = organize_resolve(plan, lookup)
    reader = _reader(path, password)
    readers: dict[str, PdfReader] = {}
    writer = PdfWriter()
    for done, step in enumerate(steps, 1):
        if check and done % 64 == 0:
            check()
        if "blank" in step:
            writer.add_blank_page(width=step["blank"][0], height=step["blank"][1])
            continue
        source = step["path"] or path
        if source != path:
            source_reader = readers.get(str(source)) or _reader(source)
            readers[str(source)] = source_reader
        else:
            source_reader = reader
        writer.add_page(source_reader.pages[step["index"]])
        if progress and done % 64 == 0:
            progress(0.1 + 0.5 * done / len(steps), f"正在组装页面 {done}/{len(steps)}")
    for position, step in enumerate(steps):
        if step["rotate"]:
            writer.pages[position].rotate(step["rotate"])
    if check:
        check()
    if progress:
        progress(0.65, "正在写入新文档")
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:
        writer.write(f)
    return out


# ---------- 文本页统计（OCR 引导与转换提示） ----------

def text_page_stats(path: Path, password: str | None = None, sample_limit: int = 0) -> dict:
    """逐页判断是否有可提取文字。sample_limit>0 时只看前 N 页（快速判断扫描件）。"""
    reader = _reader(path, password)
    total = len(reader.pages)
    limit = total if sample_limit <= 0 else min(total, sample_limit)
    has_text: list[int] = []
    for i in range(limit):
        try:
            if (reader.pages[i].extract_text() or "").strip():
                has_text.append(i + 1)
        except Exception:  # noqa: BLE001
            continue
    return {"total": total, "text_pages": has_text, "checked": limit}


# ---------- 页面管理（非破坏，输出新文件） ----------

def delete_pages(path: Path, pages: str, out: Path, password: str | None = None) -> Path:
    total = len(_reader(path, password).pages)
    drop = set(parse_pages(pages, total) or [])
    keep = [i for i in range(total) if i not in drop]
    if not keep:
        raise OpError("不能删除全部页面")
    return _write_pages(path, keep, out, password)


def extract_pages(path: Path, pages: str, out: Path, password: str | None = None) -> Path:
    total = len(_reader(path, password).pages)
    idx = parse_pages(pages, total)
    if not idx:
        raise OpError("未选择要提取的页面")
    return _write_pages(path, idx, out, password)


def rotate_pages(path: Path, pages: str, angle: int, out: Path, password: str | None = None) -> Path:
    if angle % 90:
        raise OpError("旋转角度必须是 90 的倍数")
    total = len(_reader(path, password).pages)
    idx = parse_pages(pages, total) or list(range(total))
    _write_pages(path, list(range(total)), out, password)  # 先完整复制（保留大纲）
    writer = PdfWriter(clone_from=str(out))
    for i in idx:
        writer.pages[i].rotate(angle)
    with open(out, "wb") as f:
        writer.write(f)
    return out


def insert_blank(path: Path, at: int, count: int, out: Path, password: str | None = None) -> Path:
    reader = _reader(path, password)
    total = len(reader.pages)
    if not (1 <= at <= total + 1):
        raise OpError(f"插入位置必须在 1–{total + 1} 之间")
    if count < 1 or count > 100:
        raise OpError("插入页数必须在 1–100 之间")
    writer = PdfWriter()
    writer.append(reader, import_outline=True)
    box = reader.pages[0].mediabox
    for _ in range(count):
        writer.add_blank_page(width=float(box.width), height=float(box.height))
    # 把新增的空页移动到目标位置
    new_total = total + count
    order = list(range(new_total))
    blanks = list(range(total, new_total))
    for b in blanks:
        order.remove(b)
    pos = at - 1
    order[pos:pos] = blanks
    moved = PdfWriter()
    for i in order:
        moved.add_page(writer.pages[i])
    with open(out, "wb") as f:
        moved.write(f)
    return out


def insert_pdf(path: Path, other: Path, other_pages: str | None, at: int, out: Path,
               password: str | None = None, other_password: str | None = None) -> Path:
    reader = _reader(path, password)
    other_reader = _reader(other, other_password)
    total = len(reader.pages)
    ototal = len(other_reader.pages)
    if not (1 <= at <= total + 1):
        raise OpError(f"插入位置必须在 1–{total + 1} 之间")
    oidx = parse_pages(other_pages, ototal) or list(range(ototal))
    part_a = list(range(0, at - 1))
    part_b = list(range(at - 1, total))
    writer = PdfWriter()
    for i in part_a:
        writer.add_page(reader.pages[i])
    for i in oidx:
        writer.add_page(other_reader.pages[i])
    for i in part_b:
        writer.add_page(reader.pages[i])
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:
        writer.write(f)
    return out


def move_pages(path: Path, pages: str, to: int, out: Path, password: str | None = None) -> Path:
    """把选中页移动到第 to 页的位置（1-based，指移动后在新序列中的位置）。"""
    reader = _reader(path, password)
    total = len(reader.pages)
    sel = parse_pages(pages, total) or []
    if not sel:
        raise OpError("未选择要移动的页面")
    if not (1 <= to <= total):
        raise OpError(f"目标位置必须在 1–{total} 之间")
    rest = [i for i in range(total) if i not in set(sel)]
    pos = to - 1
    order = rest[:pos] + sel + rest[pos:]
    return _write_pages(path, order, out, password, import_outline=False)


# ---------- 提取 ----------

def extract_text(path: Path, pages: str | None = None, password: str | None = None) -> list[str]:
    reader = _reader(path, password)
    total = len(reader.pages)
    idx = parse_pages(pages, total)
    idx = idx if idx is not None else range(total)
    out = []
    for i in idx:
        try:
            out.append((reader.pages[i].extract_text() or "").strip())
        except Exception:  # noqa: BLE001 — 单页失败不终止
            out.append("")
    return out


_BULLET_RE = re.compile(r"^[•·▪◦‣∙●○■□◦\-–—]\s*")
_NUM_LIST_RE = re.compile(r"^(\d{1,3})\s*[.、)）]\s*\S")


def extract_markdown(path: Path, pages: str | None = None, password: str | None = None) -> list[str]:
    """每页转为结构化 Markdown：按字体相对大小识别标题层级，行首项目符号/编号转列表。
    没有文字层的页返回空串；纯启发式，版式还原程度取决于原 PDF 的字体信息。"""
    import math

    reader = _reader(path, password)
    total = len(reader.pages)
    idx = parse_pages(pages, total)
    idx = idx if idx is not None else range(total)

    def page_markdown(page) -> str:
        frags: list[tuple[float, float, float, str]] = []  # (y, x, size, text)

        def visit(text, cm, tm, font_dict, font_size):
            if not text or not text.strip():
                return
            try:
                size = font_size * (math.hypot(tm[2], tm[3]) or 1) or font_size or 10
            except Exception:  # noqa: BLE001
                size = font_size or 10
            frags.append((-tm[5], tm[4], round(size, 1), text.replace("\r", " ").replace("\n", " ")))

        try:
            page.extract_text(visitor_text=visit)
        except Exception:  # noqa: BLE001
            return ""
        if not frags:
            return ""
        # 按行聚类：y 接近的片段合并为一行（容差随行内字号放大）
        frags.sort(key=lambda f: (f[0], f[1]))
        lines: list[list[tuple[float, float, str]]] = []
        cur: list[tuple[float, float, str]] = []
        cur_y = 0.0
        cur_max = 0.0
        for y, x, size, text in frags:
            if cur and abs(y - cur_y) <= max(2.0, cur_max * 0.4):
                cur.append((x, size, text))
                cur_max = max(cur_max, size)
            else:
                if cur:
                    lines.append(cur)
                cur = [(x, size, text)]
                cur_y = y
                cur_max = size
        if cur:
            lines.append(cur)
        rows = []
        for line in lines:
            line.sort(key=lambda f: f[0])
            text = "".join(t for _, _, t in line).strip()
            if not text:
                continue
            size = max(s for _, s, _ in line)
            rows.append((size, text))
        if not rows:
            return ""
        # 正文基准：出现最多的行字号（长度≥4 的行）
        from collections import Counter
        body = Counter(round(s, 1) for s, t in rows if len(t) >= 4)
        base = body.most_common(1)[0][0] if body else max(s for s, _ in rows)

        out_md: list[str] = []
        for size, text in rows:
            if _BULLET_RE.match(text):
                out_md.append("- " + _BULLET_RE.sub("", text, count=1).strip())
                continue
            if _NUM_LIST_RE.match(text):
                out_md.append("- " + text)
                continue
            ratio = size / base if base else 1
            if ratio >= 1.55:
                out_md.append(f"# {text}")
            elif ratio >= 1.25:
                out_md.append(f"## {text}")
            elif ratio >= 1.08 and len(text) <= 40:
                out_md.append(f"### {text}")
            else:
                out_md.append(text)
        # 相邻同类型行合并为段落；标题与列表独立
        result: list[str] = []
        para: list[str] = []
        def flush():
            if para:
                result.append("  \n".join(para) if len(para) > 1 else para[0])
                para.clear()
        for line in out_md:
            if line.startswith(("#", "- ")) or not line:
                flush()
                result.append(line)
            else:
                para.append(line)
        flush()
        return "\n\n".join(result)

    out = []
    for i in idx:
        try:
            out.append(page_markdown(reader.pages[i]).strip())
        except Exception:  # noqa: BLE001 — 单页失败不终止
            out.append("")
    return out


def outline(path: Path, password: str | None = None) -> list[dict]:
    """PDF 书签树 → [{title, page(1-based), children:[...]}]。"""
    reader = _reader(path, password)

    def page_no(dest) -> int | None:
        try:
            return reader.get_destination_page_number(dest) + 1
        except Exception:  # noqa: BLE001
            return None

    def walk(items) -> list[dict]:
        nodes = []
        for item in items:
            if isinstance(item, list):
                if nodes:
                    nodes[-1]["children"] = walk(item)
            else:
                title = getattr(item, "title", None) or "(无标题)"
                nodes.append({"title": str(title).strip(), "page": page_no(item), "children": []})
        return nodes

    try:
        return walk(reader.outline)
    except Exception:  # noqa: BLE001
        return []


def toc_markdown(nodes: list[dict], depth: int = 0) -> str:
    lines = []
    for n in nodes:
        page = f" · {n['page']}" if n.get("page") else ""
        lines.append(f"{'  ' * depth}- {n['title']}{page}")
        if n.get("children"):
            lines.append(toc_markdown(n["children"], depth + 1))
    return "\n".join([l for l in lines if l])


def extract_images(path: Path, out_dir: Path, password: str | None = None) -> list[Path]:
    reader = _reader(path, password)
    out_dir.mkdir(parents=True, exist_ok=True)
    saved: list[Path] = []
    seen_names: set[str] = set()
    for pi, page in enumerate(reader.pages, 1):
        try:
            images = list(page.images)
        except Exception:  # noqa: BLE001
            continue
        for img in images:
            name = f"p{pi:03d}_{img.name}"
            base = name
            k = 1
            while name in seen_names:
                k += 1
                stem, _, ext = base.rpartition(".")
                name = f"{stem}_{k}.{ext}" if stem else f"{base}_{k}"
            seen_names.add(name)
            try:
                target = out_dir / name
                with open(target, "wb") as f:
                    f.write(img.data)
                saved.append(target)
            except Exception:  # noqa: BLE001
                continue
    return saved


def render_pages(path: Path, out_dir: Path, pages: str | None = None, dpi: int = 150,
                 fmt: str = "png", password: str | None = None) -> list[Path]:
    if not HAS_PDFIUM:
        raise OpError("渲染引擎未安装（pypdfium2 缺失）")
    total = len(_reader(path, password).pages)
    idx = parse_pages(pages, total)
    idx = idx if idx is not None else range(total)
    out_dir.mkdir(parents=True, exist_ok=True)
    doc = pdfium.PdfDocument(str(path), password=password or "")
    stem = Path(path).stem
    outs = []
    scale = max(0.5, dpi / 72.0)
    for i in idx:
        page = doc[i]
        pil = page.render(scale=scale).to_pil()
        out = out_dir / f"{stem}-p{i + 1:03d}.{fmt}"
        pil.save(out)
        outs.append(out)
    doc.close()
    return outs


def page_sizes(path: Path, password: str | None = None) -> list[list[float]]:
    """逐页显示尺寸 [[宽, 高], …]（pt，已含页面 /Rotate），与 thumb() 的像素比例同源。"""
    if not HAS_PDFIUM:
        raise OpError("渲染引擎未安装")
    doc = pdfium.PdfDocument(str(path), password=password or "")
    try:
        return [[round(w, 1), round(h, 1)] for w, h in (doc.get_page_size(i) for i in range(len(doc)))]
    finally:
        doc.close()


def thumb(path: Path, page_1based: int, dpi: int = 60, password: str | None = None) -> bytes:
    if not HAS_PDFIUM:
        raise OpError("渲染引擎未安装")
    doc = pdfium.PdfDocument(str(path), password=password or "")
    try:
        idx = min(max(1, page_1based), len(doc)) - 1
        pil = doc[idx].render(scale=dpi / 72.0).to_pil()
        import io

        buf = io.BytesIO()
        pil.save(buf, format="PNG")
        return buf.getvalue()
    finally:
        doc.close()


# ---------- 加密 ----------

def encrypt(path: Path, out: Path, user_pw: str, owner_pw: str | None = None,
            password: str | None = None) -> Path:
    writer = PdfWriter(clone_from=_reader(path, password))
    writer.encrypt(user_password=user_pw, owner_password=owner_pw or user_pw)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:
        writer.write(f)
    return out


def decrypt(path: Path, out: Path, password: str) -> Path:
    reader = _reader(path, password)
    if not reader.is_encrypted:
        raise OpError("文档未加密")
    writer = PdfWriter()
    writer.append(reader, import_outline=True)
    out.parent.mkdir(parents=True, exist_ok=True)
    with open(out, "wb") as f:
        writer.write(f)
    return out
