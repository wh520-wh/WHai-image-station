"""Local CWD output naming (keyword + timestamp), collision-free saving, and @file reference parsing."""

from __future__ import annotations

import re
import shutil
from datetime import datetime
from pathlib import Path

IMAGE_EXTENSIONS = {".png", ".jpg", ".jpeg", ".webp", ".bmp"}

_WINDOWS_RESERVED = {
    "con",
    "prn",
    "aux",
    "nul",
    *(f"com{i}" for i in range(1, 10)),
    *(f"lpt{i}" for i in range(1, 10)),
}

_STOP_WORDS = {
    "a",
    "an",
    "the",
    "of",
    "in",
    "on",
    "at",
    "to",
    "for",
    "with",
    "and",
    "or",
    "by",
    "from",
    "is",
    "are",
    "as",
    "into",
    "一张",
    "一个",
    "一只",
    "帮我",
    "生成",
    "画一张",
    "画一个",
    "请画",
    "请生成",
}


def extract_keyword_slug(prompt: str, *, max_len: int = 24) -> str:
    """Extract a clean, filesystem-safe keyword slug (supports CJK + ASCII) from a prompt."""
    text = (prompt or "").strip()
    if not text:
        return ""

    # Remove URLs so filenames don't fill with https_...
    text = re.sub(r"https?://\S+", " ", text, flags=re.IGNORECASE)
    # Keep Unicode word characters (CJK, Latin, digits) and separators.
    tokens = re.findall(r"[\u4e00-\u9fff\u3400-\u4dbfA-Za-z0-9]+", text)
    if not tokens:
        return ""

    cleaned_parts: list[str] = []
    for raw_tok in tokens:
        tok = raw_tok.strip("_")
        if not tok:
            continue
        low = tok.lower()
        # Strip common Chinese filler prefixes when attached to a longer CJK phrase.
        if re.fullmatch(r"[\u4e00-\u9fff]+", tok):
            for prefix in ("请帮我生成", "帮我生成", "请帮我画", "请生成", "帮我画", "画一张", "画一个", "一张", "一个", "一只"):
                if tok.startswith(prefix) and len(tok) > len(prefix) + 1:
                    tok = tok[len(prefix) :]
                    break
            if tok in _STOP_WORDS:
                continue
            cleaned_parts.append(tok)
        else:
            if low in _STOP_WORDS:
                continue
            cleaned_parts.append(low)

    if not cleaned_parts:
        cleaned_parts = [t.lower() for t in tokens[:3]]

    slug = ""
    for part in cleaned_parts:
        candidate = f"{slug}_{part}" if slug else part
        if len(candidate) <= max_len:
            slug = candidate
        else:
            if not slug:
                slug = part[:max_len]
            break

    # Final strict sanitization for Windows / POSIX filenames.
    slug = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", slug)
    slug = re.sub(r"_+", "_", slug).strip("._- ")
    if slug.lower() in _WINDOWS_RESERVED:
        slug = f"img_{slug}"
    return slug[:max_len].strip("._- ")


def build_local_filename(
    prompt: str,
    ext: str,
    *,
    prefix: str = "whai",
    suffix: str = "",
    timestamp: datetime | None = None,
) -> str:
    """Build `<prefix>_<keyword>_<YYYYMMDD_HHMMSS>.<ext>` (or `<prefix>_<ts>.<ext>` if no keyword)."""
    ts = (timestamp or datetime.now()).strftime("%Y%m%d_%H%M%S")
    clean_ext = (ext or "png").lstrip(".").lower()
    if clean_ext == "jpg":
        clean_ext = "jpg"
    slug = extract_keyword_slug(prompt)
    parts = [p for p in (prefix, slug, suffix, ts) if p]
    return f"{'_'.join(parts)}.{clean_ext}"


def allocate_unique_path(directory: Path, filename: str) -> Path:
    """Return a non-colliding file path inside `directory` without overwriting existing files."""
    base = directory / filename
    if not base.exists():
        return base
    stem = base.stem
    suffix = base.suffix
    idx = 2
    while True:
        candidate = directory / f"{stem}_{idx}{suffix}"
        if not candidate.exists():
            return candidate
        idx += 1


def copy_generated_to_dir(
    source_paths: list[str],
    directory: Path,
    prompt: str,
    *,
    fallback_ext: str = "png",
    timestamp: datetime | None = None,
) -> tuple[list[str], str]:
    """Copy archived gallery outputs into `directory` with keyword+timestamp names.

    Never fails the paid generation if `directory` is unwritable; returns `(copied_paths, warning)`.
    """
    if not source_paths:
        return [], ""
    ts = timestamp or datetime.now()
    copied: list[str] = []
    try:
        directory.mkdir(parents=True, exist_ok=True)
        total = len(source_paths)
        for idx, src_str in enumerate(source_paths, start=1):
            src = Path(src_str)
            if not src.is_file():
                continue
            ext = src.suffix.lstrip(".").lower() or fallback_ext
            base_name = build_local_filename(prompt, ext, timestamp=ts)
            if total > 1:
                stem = Path(base_name).stem
                base_name = f"{stem}_{idx}.{ext}"
            dest = allocate_unique_path(directory, base_name)
            shutil.copy2(src, dest)
            copied.append(str(dest))
    except OSError as exc:
        return copied, f"当前目录不可写入（{exc}），原图已安全保留在作品库中。"
    return copied, ""


def copy_edited_to_dir(
    source_path: str,
    directory: Path,
    input_path: str,
    operation: str,
    *,
    timestamp: datetime | None = None,
) -> tuple[str, str]:
    """Copy an offline-edited image into `directory` with `<stem>_<op>_<ts>.<ext>`."""
    src = Path(source_path)
    if not src.is_file():
        return "", ""
    ts = timestamp or datetime.now()
    ext = src.suffix.lstrip(".").lower() or "png"
    stem = extract_keyword_slug(Path(input_path).stem, max_len=20) or "image"
    op_clean = re.sub(r"[^a-z0-9]+", "", (operation or "edit").lower()) or "edit"
    filename = f"whai_{stem}_{op_clean}_{ts.strftime('%Y%m%d_%H%M%S')}.{ext}"
    try:
        directory.mkdir(parents=True, exist_ok=True)
        dest = allocate_unique_path(directory, filename)
        shutil.copy2(src, dest)
        return str(dest), ""
    except OSError as exc:
        return "", f"当前目录不可写入（{exc}），处理结果已安全保留在作品库中。"


def parse_inline_references(text: str, *, cwd: Path | None = None) -> tuple[str, list[str], str]:
    """Extract one or more `@path/to/image.png` / `@https://...` references and optional `@mask:path.png`.

    Only consumes tokens that resolve to an existing file (or http(s) URL), so normal emails or
    `@mentions` inside prompts remain untouched.
    """
    raw = (text or "").strip()
    if "@" not in raw:
        return raw, [], ""
    base_dir = cwd or Path.cwd()

    pattern = re.compile(r'(?:^|(?<=\s))@(mask:)?(?:"([^"]+)"|\'([^\']+)\'|([^\s]+))', flags=re.IGNORECASE)
    refs: list[str] = []
    mask_path = ""
    spans_to_remove: list[tuple[int, int]] = []

    for match in pattern.finditer(raw):
        is_mask = bool(match.group(1))
        candidate = (match.group(2) or match.group(3) or match.group(4) or "").strip()
        if not candidate:
            continue
        resolved = ""
        if candidate.lower().startswith(("http://", "https://")):
            resolved = candidate
        else:
            path_obj = Path(candidate).expanduser()
            if not path_obj.is_absolute():
                path_obj = (base_dir / path_obj).resolve()
            if path_obj.is_file():
                resolved = str(path_obj)
        if not resolved:
            continue
        spans_to_remove.append((match.start(), match.end()))
        if is_mask:
            mask_path = resolved
        elif resolved not in refs:
            refs.append(resolved)

    if not spans_to_remove:
        return raw, [], ""

    cleaned = raw
    for start, end in reversed(spans_to_remove):
        cleaned = cleaned[:start] + cleaned[end:]
    cleaned = re.sub(r"\s{2,}", " ", cleaned).strip()
    return cleaned, refs, mask_path


def parse_inline_reference(text: str, *, cwd: Path | None = None) -> tuple[str, str]:
    """Backward-compatible single-reference wrapper around `parse_inline_references`."""
    cleaned, refs, _ = parse_inline_references(text, cwd=cwd)
    return cleaned, (refs[0] if refs else "")
