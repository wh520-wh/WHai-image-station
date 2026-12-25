"""Local image files shared by generation, saved references, backups and tools."""

from __future__ import annotations

import hashlib
import io
import math
import os
import shutil
import tempfile
import threading
from pathlib import Path
from typing import TypedDict
from uuid import uuid4

from PIL import Image, ImageDraw, ImageOps

from src.config import constants
from src.config.utils import get_thumbnail_path

EXTENSIONS = {"PNG": ".png", "JPEG": ".jpg", "WEBP": ".webp"}
MAX_BYTES = 50 * 1024 * 1024
MAX_PIXELS = 40_000_000
_reference_publish_lock = threading.Lock()


class ImageInfo(TypedDict):
    path: str
    name: str
    width: int
    height: int
    format: str
    bytes: int
    sizeText: str
    hasAlpha: bool


class ImageEditInfo(ImageInfo):
    operation: str
    savedPercent: float


def reference_dir() -> Path:
    return Path(constants.GENERATIONS_DIR).parent / "references"


def edit_dir() -> Path:
    return Path(constants.GENERATIONS_DIR).parent / "edits"


def _check_image(image):
    if image.format not in EXTENSIONS:
        raise ValueError("请选择 PNG、JPEG 或 WebP 图片。")
    if image.width * image.height > MAX_PIXELS:
        raise ValueError("图片超过 4000 万像素，请先缩小后再处理。")
    if getattr(image, "is_animated", False):
        raise ValueError("暂不支持动画图片，请选择静态图片。")


def _has_alpha(image):
    return "A" in image.getbands() or "transparency" in image.info


def _describe_image(source: Path, image, image_format: str, size: int) -> ImageInfo:
    width, height = image.size
    if image.getexif().get(274) in (5, 6, 7, 8):
        width, height = height, width
    return {
        "path": str(source.resolve()), "name": source.name,
        "width": width, "height": height, "format": image_format, "bytes": size,
        "sizeText": f"{size / 1024**2:.2f} MB" if size >= 1024**2 else f"{size / 1024:.1f} KB",
        "hasAlpha": _has_alpha(image),
    }


def inspect_image(path: str) -> ImageInfo:
    source = Path(path)
    if not source.is_file():
        raise ValueError("图片文件不存在，请重新选择。")
    size = source.stat().st_size
    if size > MAX_BYTES:
        raise ValueError("图片不能超过 50 MB。")
    with Image.open(source) as image:
        _check_image(image)
        image.verify()
    with Image.open(source) as image:
        return _describe_image(source, image, str(image.format), size)


def _image_format(data: bytes) -> str:
    if len(data) > MAX_BYTES:
        raise ValueError("参考图不能超过 50 MB。")
    with Image.open(io.BytesIO(data)) as image:
        _check_image(image)
        image_format = str(image.format)
        image.verify()
    return image_format


def read_image_data(path: str) -> tuple[bytes, str]:
    source = Path(path)
    if not source.is_file():
        raise ValueError("图片文件不存在，请重新选择。")
    with source.open("rb") as stream:
        if os.fstat(stream.fileno()).st_size > MAX_BYTES:
            raise ValueError("图片不能超过 50 MB。")
        data = stream.read(MAX_BYTES + 1)
    return data, _image_format(data)


def _store_reference(data: bytes, image_format: str) -> tuple[str, bool]:
    suffix = EXTENSIONS[image_format]
    folder = reference_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = folder / (hashlib.sha256(data).hexdigest() + suffix)
    if target.is_file():
        return str(target), False
    handle, staging = tempfile.mkstemp(dir=folder, suffix=".tmp")
    try:
        with os.fdopen(handle, "wb") as stream:
            stream.write(data)
        # Recheck publication under the lock so only one concurrent writer owns rollback.
        with _reference_publish_lock:
            if target.is_file():
                return str(target), False
            os.replace(staging, target)
    finally:
        Path(staging).unlink(missing_ok=True)
    return str(target), True


def store_reference(data: bytes) -> tuple[str, bool]:
    return _store_reference(data, _image_format(data))


def retain_reference(path: str) -> str:
    data, image_format = read_image_data(path)
    return _store_reference(data, image_format)[0]


def ensure_mask_png_bytes(data: bytes) -> bytes:
    """Normalize a mask image to RGBA PNG (transparent pixels mark regions to edit)."""
    with Image.open(io.BytesIO(data)) as original:
        _check_image(original)
        if original.format == "PNG" and _has_alpha(original):
            return data
        img = ImageOps.exif_transpose(original).convert("RGBA")
        buf = io.BytesIO()
        img.save(buf, "PNG", optimize=True)
        return buf.getvalue()


def render_mask_from_strokes(base_image_path: str, strokes: list[dict]) -> str:
    """Render normalized brush strokes into an RGBA PNG mask matching `base_image_path` dimensions.

    Standard OpenAI/GPT-Image inpainting mask semantics:
    - Opaque pixels (alpha=255): preserved untouched
    - Transparent pixels (alpha=0): painted regions to regenerate
    """
    if not strokes:
        raise ValueError("请先在图片上涂抹需要局部重绘的区域。")
    with Image.open(base_image_path) as base:
        _check_image(base)
        oriented = ImageOps.exif_transpose(base)
        width, height = oriented.size
    mask = Image.new("RGBA", (width, height), (255, 255, 255, 255))
    draw = ImageDraw.Draw(mask)
    short_edge = max(1, min(width, height))
    for stroke in strokes:
        points = stroke.get("points") or []
        if not points:
            continue
        is_eraser = bool(stroke.get("erase", False))
        fill = (255, 255, 255, 255) if is_eraser else (0, 0, 0, 0)
        radius = max(1, round(float(stroke.get("radius", 0.04)) * short_edge))
        pixel_points = [
            (
                max(0, min(width - 1, round(float(pt[0]) * width))),
                max(0, min(height - 1, round(float(pt[1]) * height))),
            )
            for pt in points
            if isinstance(pt, (list, tuple)) and len(pt) >= 2
        ]
        if not pixel_points:
            continue
        for x, y in pixel_points:
            draw.ellipse((x - radius, y - radius, x + radius, y + radius), fill=fill)
        if len(pixel_points) > 1:
            draw.line(pixel_points, fill=fill, width=radius * 2, joint="curve")
    buf = io.BytesIO()
    mask.save(buf, "PNG", optimize=True)
    return _store_reference(buf.getvalue(), "PNG")[0]


def _flatten_to_rgb(image):
    if image.mode == "RGB":
        return image
    rgba = image.convert("RGBA")
    flattened = Image.new("RGB", rgba.size, "white")
    flattened.paste(rgba, mask=rgba.getchannel("A"))
    return flattened


def _write_thumbnail(image, path: str):
    thumb_path = get_thumbnail_path(path)
    Path(thumb_path).parent.mkdir(parents=True, exist_ok=True)
    ratio = min(1, 320 / max(image.size))
    if ratio < 1:
        image = image.resize(
            (max(1, round(image.width * ratio)), max(1, round(image.height * ratio))),
            Image.Resampling.LANCZOS,
            reducing_gap=2.0,
        )
    _flatten_to_rgb(image).save(thumb_path, "JPEG", quality=85, optimize=True)


def create_thumbnail(path: str):
    thumb_path = get_thumbnail_path(path)
    if not thumb_path:
        return
    with Image.open(path) as original:
        image = ImageOps.exif_transpose(original)
        _write_thumbnail(image, path)


def export_processed_images(images: list[tuple[str, str]], directory: str) -> tuple[int, list[str]]:
    """Copy results under their source names, reserving new files without overwriting."""
    folder = Path(directory)
    folder.mkdir(parents=True, exist_ok=True)
    exported = 0
    errors = []
    suffixes: dict[str, int] = {}
    for path, name in images:
        source = Path(path)
        stem = Path(name).stem
        key = os.path.normcase(stem + source.suffix)
        target = None
        try:
            with source.open("rb") as original:
                while True:
                    suffix = suffixes.get(key, 0)
                    suffixes[key] = suffix + 1
                    candidate = folder / (stem + (f"_{suffix}" if suffix else "") + source.suffix)
                    try:
                        output = candidate.open("xb")
                        target = candidate
                        break
                    except FileExistsError:
                        continue
                with output:
                    shutil.copyfileobj(original, output)
            exported += 1
        except OSError as error:
            if target is not None:
                target.unlink(missing_ok=True)
            errors.append(f"{name}：{error}")
    return exported, errors


def validate_edit_options(operation: str, output_format: str, edge: int, quality: int,
                          crop: list[float] | None = None, rotation: int = 90) -> str:
    if operation not in {"convert", "resize", "compress", "crop", "rotate"}:
        raise ValueError("请选择图片处理工具。")
    fmt = output_format.upper()
    if fmt == "JPG":
        fmt = "JPEG"
    if fmt not in EXTENSIONS:
        raise ValueError("输出格式必须为 PNG、JPEG 或 WebP。")
    if not 1 <= quality <= 100:
        raise ValueError("品质需要在 1–100 之间。")
    if operation == "resize" and not 64 <= edge <= 8192:
        raise ValueError("最长边需要在 64–8192 像素之间。")
    if operation == "crop":
        if (not crop or len(crop) != 4 or any(not math.isfinite(value) for value in crop)
                or not (0 <= crop[0] < crop[2] <= 1 and 0 <= crop[1] < crop[3] <= 1)):
            raise ValueError("请在原图上选择有效裁切区域。")
    if operation == "rotate" and rotation not in {90, 180, 270}:
        raise ValueError("旋转角度需要为 90、180 或 270 度。")
    return fmt


def edit_output_path(task_id: str, output_format: str) -> str:
    return str(edit_dir() / (task_id + EXTENSIONS[output_format.upper()]))


def process_image(path: str, operation: str, output_format: str, edge: int, quality: int,
                  crop: list[float] | None = None, rotation: int = 90,
                  output_path: str | None = None) -> ImageEditInfo:
    fmt = validate_edit_options(operation, output_format, edge, quality, crop, rotation)
    data, _ = read_image_data(path)
    folder = edit_dir()
    folder.mkdir(parents=True, exist_ok=True)
    target = Path(output_path) if output_path else folder / (uuid4().hex + EXTENSIONS[fmt])
    if target.parent.resolve() != folder.resolve() or target.exists():
        raise ValueError("输出位置无效或结果文件已存在。")
    handle, staging = tempfile.mkstemp(dir=folder, suffix=".tmp")
    os.close(handle)
    try:
        with Image.open(io.BytesIO(data)) as original:
            image = ImageOps.exif_transpose(original)
            if operation == "crop" and crop:
                left = min(image.width - 1, round(crop[0] * image.width))
                top = min(image.height - 1, round(crop[1] * image.height))
                right = max(left + 1, min(image.width, round(crop[2] * image.width)))
                bottom = max(top + 1, min(image.height, round(crop[3] * image.height)))
                image = image.crop((left, top, right, bottom))
            elif operation == "rotate":
                image = image.transpose({90: Image.Transpose.ROTATE_270, 180: Image.Transpose.ROTATE_180,
                                         270: Image.Transpose.ROTATE_90}[rotation])
            if operation == "resize":
                image.thumbnail((edge, edge), Image.Resampling.LANCZOS)
            if fmt == "JPEG":
                image = _flatten_to_rgb(image)
            elif image.mode not in {"RGB", "RGBA"}:
                image = image.convert("RGBA" if _has_alpha(image) else "RGB")
            options: dict = {"optimize": True} if fmt == "PNG" else {"quality": quality}
            if fmt == "PNG":
                options["compress_level"] = 9 if operation == "compress" else 6
            if fmt == "JPEG":
                options["optimize"] = True
            if fmt == "WEBP":
                options["method"] = 6 if operation == "compress" else 4
            if original.info.get("icc_profile") and original.mode in {"RGB", "RGBA", "P"}:
                options["icc_profile"] = original.info["icc_profile"]
            image.save(staging, fmt, **options)
            os.replace(staging, target)
            _write_thumbnail(image, str(target))
            size = target.stat().st_size
            result = _describe_image(target, image, fmt, size)
        return {
            **result,
            "operation": operation,
            "savedPercent": round((1 - result["bytes"] / max(1, len(data))) * 100, 1),
        }
    except BaseException:
        target.unlink(missing_ok=True)
        Path(get_thumbnail_path(str(target))).unlink(missing_ok=True)
        raise
    finally:
        Path(staging).unlink(missing_ok=True)
