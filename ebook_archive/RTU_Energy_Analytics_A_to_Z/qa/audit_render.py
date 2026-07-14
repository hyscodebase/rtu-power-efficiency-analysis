"""Audit a rendered ebook without making network requests.

The two positional arguments are retained for compatibility with the original
script.  A v2 audit also requires the PDF and HTML that produced the render so
that the JSON can bind visual, textual, and link checks to exact artifacts.
"""

from __future__ import annotations

import argparse
import base64
import hashlib
import json
import re
import sys
import unicodedata
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Iterable, Sequence
from urllib.parse import unquote, urlsplit

import PIL
from PIL import Image, ImageDraw, ImageFont, ImageOps


QA_SCHEMA_VERSION = 2
PAGE_PATTERN = re.compile(r"^page-(\d+)\.png$")
BARE_URL_PATTERN = re.compile(r"(?i)\b(?:https?://|www\.)[^\s<>\"']+")
RAW_LATEX_PATTERNS = (
    re.compile(
        r"\\(?:begin|end|frac|sqrt|sum|prod|int|text|mathrm|mathbf|left|right|"
        r"cdot|times|qquad|quad|Delta|mu|sigma|alpha|beta|gamma|theta|lambda|phi)\b"
    ),
    re.compile(r"\\[,;]"),
    re.compile(r"\\[\[(].+?\\[\])]", re.DOTALL),
    re.compile(r"(?<!\\)\$\$?[^\n$]+?\$\$?"),
)
NON_RENDERED_TAGS = frozenset({"script", "style", "template", "noscript"})
CONTENT_AUDIT_IGNORED_TAGS = NON_RENDERED_TAGS | {"code", "pre"}
ALLOWED_URL_SCHEMES = frozenset({"http", "https", "mailto", "tel"})


def sha256_bytes(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()


def sha256_file(path: Path, block_size: int = 1024 * 1024) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(block_size), b""):
            digest.update(block)
    return digest.hexdigest()


def artifact_record(path: Path, label: str) -> dict[str, Any]:
    # Persist the stable build label, never an ephemeral staging path.
    record: dict[str, Any] = {"label": label, "path": label}
    try:
        record.update(
            {
                "exists": path.is_file(),
                "bytes": path.stat().st_size,
                "sha256": sha256_file(path),
            }
        )
    except (OSError, ValueError) as error:
        record.update({"exists": False, "bytes": None, "sha256": None, "error": str(error)})
    return record


def parse_page_number(path: Path) -> int:
    match = PAGE_PATTERN.fullmatch(path.name)
    if not match:
        raise ValueError(f"not a rendered page filename: {path.name}")
    page = int(match.group(1))
    if page < 1:
        raise ValueError(f"page number must be positive: {path.name}")
    return page


def discover_page_paths(pages_dir: Path) -> tuple[list[tuple[int, Path]], list[str]]:
    discovered: list[tuple[int, Path]] = []
    invalid_names: list[str] = []
    for path in pages_dir.glob("page-*.png") if pages_dir.is_dir() else []:
        try:
            discovered.append((parse_page_number(path), path))
        except ValueError:
            invalid_names.append(path.name)
    discovered.sort(key=lambda item: (item[0], item[1].name))
    return discovered, sorted(invalid_names)


def page_metrics(path: Path, page: int | None = None) -> dict[str, Any]:
    """Return deterministic visual and file metrics for one rendered PNG."""

    page_number = page if page is not None else parse_page_number(path)
    with Image.open(path) as source:
        source.load()
        gray = source.convert("L")
        width, height = gray.size
        if width <= 0 or height <= 0:
            raise ValueError(f"invalid image dimensions for {path}: {width}x{height}")
        ink = gray.point(lambda value: 255 if value < 245 else 0)
        bbox = ink.getbbox()
        histogram = gray.histogram()
        ink_pixels = sum(histogram[:245])
        edge_band = max(3, round(min(width, height) * 0.008))
        crops = {
            "top": gray.crop((0, 0, width, edge_band)),
            "bottom": gray.crop((0, height - edge_band, width, height)),
            "left": gray.crop((0, 0, edge_band, height)),
            "right": gray.crop((width - edge_band, 0, width, height)),
        }
        edge_by_side = {
            side: sum(crop.histogram()[:245]) for side, crop in crops.items()
        }
        edge_pixels = sum(edge_by_side.values())
        bbox_touches_edge = bool(
            bbox
            and (bbox[0] < edge_band or bbox[1] < edge_band or bbox[2] > width - edge_band or bbox[3] > height - edge_band)
        )

    return {
        "page": page_number,
        "filename": path.name,
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
        "width": width,
        "height": height,
        "ink_ratio": round(ink_pixels / (width * height), 6),
        "content_bbox": list(bbox) if bbox else None,
        "edge_band_pixels": edge_band,
        "edge_ink_pixels": edge_pixels,
        "edge_ink_by_side": edge_by_side,
        "overflow_risk": bool(edge_pixels or bbox_touches_edge),
    }


def canonical_rendered_pages_sha256(page_records: Sequence[dict[str, Any]]) -> str:
    """Hash a canonical page manifest, independent of absolute paths."""

    canonical = [
        {
            "page": int(item["page"]),
            "filename": str(item["filename"]),
            "bytes": int(item["bytes"]),
            "sha256": str(item["sha256"]),
        }
        for item in sorted(page_records, key=lambda item: int(item["page"]))
    ]
    payload = json.dumps(canonical, ensure_ascii=True, sort_keys=True, separators=(",", ":"))
    return sha256_bytes(payload.encode("ascii"))


def make_sheet(paths: Sequence[Path], output: Path, columns: int = 4) -> None:
    if not paths:
        raise ValueError("cannot create an empty contact sheet")
    if columns < 1:
        raise ValueError("contact-sheet columns must be positive")
    thumb_width = 210
    label_height = 24
    thumb_height = round(thumb_width * (841 / 594))
    rows = (len(paths) + columns - 1) // columns
    sheet = Image.new(
        "RGB", (columns * thumb_width, rows * (thumb_height + label_height)), "#D7DEDC"
    )
    draw = ImageDraw.Draw(sheet)
    try:
        font = ImageFont.load_default(size=16)
    except TypeError:  # Pillow before the optional size parameter.
        font = ImageFont.load_default()
    for position, path in enumerate(paths):
        row, column = divmod(position, columns)
        x = column * thumb_width
        y = row * (thumb_height + label_height)
        with Image.open(path) as source:
            source.load()
            thumb = ImageOps.contain(source.convert("RGB"), (thumb_width - 8, thumb_height - 8))
        page_x = x + (thumb_width - thumb.width) // 2
        page_y = y + label_height + (thumb_height - thumb.height) // 2
        sheet.paste(thumb, (page_x, page_y))
        draw.text((x + 7, y + 3), f"p.{parse_page_number(path)}", fill="#172321", font=font)
    output.parent.mkdir(parents=True, exist_ok=True)
    sheet.save(output, format="PNG", optimize=True)


def build_contact_sheets(
    numbered_paths: Sequence[tuple[int, Path]], output_dir: Path, batch_size: int = 20
) -> tuple[list[dict[str, Any]], list[str]]:
    records: list[dict[str, Any]] = []
    errors: list[str] = []
    if batch_size < 1:
        return records, ["contact-sheet batch size must be positive"]
    for stale in output_dir.glob("contact-*.png"):
        try:
            stale.unlink()
        except OSError as error:
            errors.append(f"unable to remove stale contact sheet {stale.name}: {error}")
    for start in range(0, len(numbered_paths), batch_size):
        batch = list(numbered_paths[start : start + batch_size])
        page_numbers = [item[0] for item in batch]
        filename = f"contact-{page_numbers[0]:03d}-{page_numbers[-1]:03d}.png"
        target = output_dir / filename
        try:
            make_sheet([item[1] for item in batch], target)
            records.append(
                {
                    "filename": filename,
                    "page_start": page_numbers[0],
                    "page_end": page_numbers[-1],
                    "pages": page_numbers,
                    "bytes": target.stat().st_size,
                    "sha256": sha256_file(target),
                }
            )
        except (OSError, ValueError) as error:
            errors.append(f"unable to create {filename}: {error}")
    return records, errors


class EbookHTMLParser(HTMLParser):
    """Collect link, image, figure, anchor, and visible-text evidence."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.stack: list[str] = []
        self.anchors: set[str] = set()
        self.hrefs: list[str] = []
        self.image_sources: list[str] = []
        self.figure_count = 0
        self.visible_text: list[str] = []
        self.content_audit_text: list[str] = []
        self.unlinked_audit_text: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        tag = tag.lower()
        attr = {name.lower(): value for name, value in attrs}
        if attr.get("id"):
            self.anchors.add(str(attr["id"]))
        if tag == "a":
            if attr.get("name"):
                self.anchors.add(str(attr["name"]))
            if "href" in attr:
                self.hrefs.append("" if attr["href"] is None else str(attr["href"]))
        if tag == "img" and "src" in attr:
            self.image_sources.append("" if attr["src"] is None else str(attr["src"]))
        if tag == "figure":
            self.figure_count += 1
        self.stack.append(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        tag = tag.lower()
        for index in range(len(self.stack) - 1, -1, -1):
            if self.stack[index] == tag:
                del self.stack[index:]
                break

    def handle_data(self, data: str) -> None:
        active = set(self.stack)
        if not active.intersection(NON_RENDERED_TAGS):
            self.visible_text.append(data)
        if not active.intersection(CONTENT_AUDIT_IGNORED_TAGS):
            self.content_audit_text.append(data)
            if "a" not in active:
                self.unlinked_audit_text.append(data)


def _has_forbidden_url_characters(value: str) -> bool:
    return any(character.isspace() or ord(character) < 32 for character in value)


def valid_external_url(value: str) -> bool:
    if not value or _has_forbidden_url_characters(value):
        return False
    try:
        parts = urlsplit(value)
        _ = parts.port
    except (ValueError, UnicodeError):
        return False
    scheme = parts.scheme.lower()
    if scheme in {"http", "https"}:
        return bool(parts.netloc and parts.hostname)
    if scheme == "mailto":
        return bool(parts.path and "@" in parts.path)
    if scheme == "tel":
        return bool(parts.path)
    return False


def _trim_bare_url(value: str) -> str:
    return value.rstrip(".,;:!?)]}>'\"’”")


def find_bare_urls(text: str) -> list[str]:
    return sorted({_trim_bare_url(match.group(0)) for match in BARE_URL_PATTERN.finditer(text)})


def find_raw_latex(text: str, limit: int = 50) -> list[str]:
    matches: set[str] = set()
    for pattern in RAW_LATEX_PATTERNS:
        for match in pattern.finditer(text):
            snippet = re.sub(r"\s+", " ", match.group(0)).strip()
            matches.add(snippet[:160])
            if len(matches) >= limit:
                return sorted(matches)
    return sorted(matches)


def _validate_data_image(source: str) -> bool:
    if not source.startswith("data:image/") or "," not in source:
        return False
    header, payload = source.split(",", 1)
    if not payload:
        return False
    if ";base64" not in header.lower():
        return bool(unquote(payload))
    try:
        return bool(base64.b64decode(payload, validate=True))
    except (ValueError, base64.binascii.Error):
        return False


def _local_target_path(value: str, base_dir: Path) -> Path | None:
    parts = urlsplit(value)
    if parts.scheme == "file":
        return Path(unquote(parts.path))
    if parts.scheme or parts.netloc:
        return None
    path = unquote(parts.path)
    return (base_dir / path).resolve() if path else None


def inspect_html(
    html_text: str, base_dir: Path, current_filename: str = "", expected_figures: int | None = None
) -> dict[str, Any]:
    parser = EbookHTMLParser()
    parser.feed(html_text)
    parser.close()

    internal_links: list[str] = []
    external_links: list[str] = []
    local_links: list[str] = []
    unresolved_anchors: list[str] = []
    missing_local_targets: list[str] = []
    invalid_urls: list[str] = []
    for original in parser.hrefs:
        href = original.strip()
        if not href or _has_forbidden_url_characters(href):
            invalid_urls.append(original)
            continue
        parts = urlsplit(href)
        scheme = parts.scheme.lower()
        if scheme:
            if scheme in ALLOWED_URL_SCHEMES and valid_external_url(href):
                external_links.append(href)
            else:
                invalid_urls.append(href)
            continue
        if parts.netloc:
            candidate = f"https:{href}" if href.startswith("//") else href
            if valid_external_url(candidate):
                external_links.append(candidate)
            else:
                invalid_urls.append(href)
            continue
        fragment = unquote(parts.fragment)
        same_document = not parts.path or unquote(parts.path) == current_filename
        if fragment and same_document:
            internal_links.append(href)
            if fragment not in parser.anchors:
                unresolved_anchors.append(href)
            continue
        target = _local_target_path(href, base_dir)
        local_links.append(href)
        if target is None or not target.exists():
            missing_local_targets.append(href)

    missing_images: list[str] = []
    invalid_images: list[str] = []
    remote_images: list[str] = []
    for source in dict.fromkeys(parser.image_sources):
        value = source.strip()
        if value.startswith("data:"):
            if not _validate_data_image(value):
                invalid_images.append("invalid data:image URI")
            continue
        parts = urlsplit(value)
        if parts.scheme in {"http", "https"} or parts.netloc:
            remote_images.append(value)
            continue
        target = _local_target_path(value, base_dir) if value else None
        if target is None:
            invalid_images.append(value)
        elif not target.is_file():
            missing_images.append(value)

    bare_urls = find_bare_urls("\n".join(parser.unlinked_audit_text))
    raw_latex = find_raw_latex("\n".join(parser.content_audit_text))
    visible_text = unicodedata.normalize("NFC", "\n".join(parser.visible_text))
    report = {
        "html_utf8_valid": True,
        "anchor_count": len(parser.anchors),
        "href_count": len(parser.hrefs),
        "internal_link_count": len(internal_links),
        "internal_links": sorted(internal_links),
        "external_link_count": len(external_links),
        "external_urls": sorted(set(external_links)),
        "local_link_count": len(local_links),
        "local_links": sorted(local_links),
        "unresolved_anchors": sorted(set(unresolved_anchors)),
        "missing_local_targets": sorted(set(missing_local_targets)),
        "invalid_urls": sorted(set(invalid_urls)),
        "bare_unlinked_urls": bare_urls,
        "image_count": len(parser.image_sources),
        "unique_image_source_count": len(set(parser.image_sources)),
        "missing_images": sorted(set(missing_images)),
        "invalid_images": sorted(set(invalid_images)),
        "remote_images": sorted(set(remote_images)),
        "raw_latex_outside_code_style": raw_latex,
        "figure_count": parser.figure_count,
        "expected_figures": expected_figures,
        "figure_count_matches_expected": expected_figures is None
        or parser.figure_count == expected_figures,
        "visible_text": visible_text,
    }
    report["links"] = {
        key: report[key]
        for key in (
            "anchor_count",
            "href_count",
            "internal_link_count",
            "internal_links",
            "external_link_count",
            "external_urls",
            "local_link_count",
            "local_links",
            "unresolved_anchors",
            "missing_local_targets",
            "invalid_urls",
            "bare_unlinked_urls",
        )
    }
    report["images"] = {
        key: report[key]
        for key in (
            "image_count",
            "unique_image_source_count",
            "missing_images",
            "invalid_images",
            "remote_images",
        )
    }
    report["raw_latex"] = {
        "count": len(raw_latex),
        "matches": raw_latex,
    }
    report["figures"] = {
        "count": parser.figure_count,
        "expected": expected_figures,
        "matches_expected": report["figure_count_matches_expected"],
    }
    return report


def audit_html(path: Path, expected_figures: int | None = None) -> dict[str, Any]:
    try:
        html_text = path.read_text(encoding="utf-8", errors="strict")
    except UnicodeDecodeError as error:
        html_text = path.read_text(encoding="utf-8", errors="replace")
        report = inspect_html(html_text, path.parent, path.name, expected_figures)
        report["html_utf8_valid"] = False
        report["decode_error"] = str(error)
        return report
    return inspect_html(html_text, path.parent, path.name, expected_figures)


def is_hangul_codepoint(codepoint: int) -> bool:
    return any(
        start <= codepoint <= end
        for start, end in (
            (0x1100, 0x11FF),
            (0x3130, 0x318F),
            (0xA960, 0xA97F),
            (0xAC00, 0xD7A3),
            (0xD7B0, 0xD7FF),
        )
    )


def hangul_codepoints(text: str) -> set[int]:
    return {ord(character) for character in unicodedata.normalize("NFC", text) if is_hangul_codepoint(ord(character))}


def format_codepoints(values: Iterable[int]) -> list[str]:
    return [f"U+{value:04X}" for value in sorted(set(values))]


def parse_codepoints(values: Any) -> tuple[set[int], list[str]]:
    result: set[int] = set()
    errors: list[str] = []
    if not isinstance(values, list):
        return result, ["unique_hangul_codepoints is not a list"]
    for value in values:
        try:
            if isinstance(value, int):
                codepoint = value
            else:
                text = str(value).strip().upper()
                codepoint = int(text[2:] if text.startswith("U+") else text, 16)
            if not is_hangul_codepoint(codepoint):
                errors.append(f"non-Hangul codepoint in metadata: {value}")
            else:
                result.add(codepoint)
        except (TypeError, ValueError):
            errors.append(f"invalid codepoint in metadata: {value}")
    return result, errors


def _integer(value: Any) -> int | None:
    if isinstance(value, bool):
        return None
    try:
        result = int(value)
    except (TypeError, ValueError):
        return None
    return result if result >= 0 else None


def load_render_metadata(path: Path) -> tuple[dict[str, Any], list[str]]:
    try:
        payload = json.loads(path.read_text(encoding="utf-8"))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as error:
        return {}, [f"unable to read render metadata: {error}"]
    if not isinstance(payload, dict):
        return {}, ["render metadata root is not an object"]
    return payload, []


def normalize_metadata_pages(metadata: dict[str, Any]) -> tuple[list[dict[str, Any]], list[str]]:
    raw_pages = metadata.get("pages")
    if not isinstance(raw_pages, list):
        return [], ["render metadata pages is not a list"]
    pages: list[dict[str, Any]] = []
    errors: list[str] = []
    for index, raw in enumerate(raw_pages, 1):
        if not isinstance(raw, dict):
            errors.append(f"metadata page entry {index} is not an object")
            continue
        page = _integer(raw.get("page"))
        width = _integer(raw.get("render_width_pixels", raw.get("width")))
        height = _integer(raw.get("render_height_pixels", raw.get("height")))
        text_count = _integer(raw.get("text_char_count", raw.get("text_chars")))
        replacement_count = _integer(raw.get("replacement_char_count", 0))
        control_count = _integer(raw.get("control_char_count", 0))
        unexpected_control_count = _integer(raw.get("unexpected_control_char_count", 0))
        internal_count = _integer(raw.get("internal_link_annotation_count", 0))
        external_count = _integer(raw.get("external_link_annotation_count", 0))
        unclassified_count = _integer(raw.get("unclassified_link_annotation_count", 0))
        if not page:
            errors.append(f"metadata page entry {index} has no positive page number")
            continue
        required = {
            "render_width_pixels": width,
            "render_height_pixels": height,
            "text_char_count": text_count,
            "replacement_char_count": replacement_count,
            "control_char_count": control_count,
            "unexpected_control_char_count": unexpected_control_count,
            "internal_link_annotation_count": internal_count,
            "external_link_annotation_count": external_count,
            "unclassified_link_annotation_count": unclassified_count,
        }
        missing = [name for name, value in required.items() if value is None]
        if missing:
            errors.append(f"metadata page {page} has invalid fields: {', '.join(missing)}")
        pages.append(
            {
                "page": page,
                "png": str(raw.get("png", f"page-{page:03d}.png")),
                "media_width_points": raw.get("media_width_points"),
                "media_height_points": raw.get("media_height_points"),
                **required,
                "external_urls": sorted(
                    {str(value) for value in raw.get("external_urls", [])}
                )
                if isinstance(raw.get("external_urls", []), list)
                else [],
            }
        )
    pages.sort(key=lambda item: item["page"])
    if len({item["page"] for item in pages}) != len(pages):
        errors.append("render metadata contains duplicate page numbers")
    return pages, errors


def page_sequence_audit(
    numbered_paths: Sequence[tuple[int, Path]], metrics: Sequence[dict[str, Any]], metadata_pages: Sequence[dict[str, Any]], expected_count: int | None
) -> dict[str, Any]:
    actual_numbers = [item[0] for item in numbered_paths]
    unique_numbers = sorted(set(actual_numbers))
    expected_numbers = list(range(1, expected_count + 1)) if expected_count else []
    metadata_numbers = [item["page"] for item in metadata_pages]
    metadata_by_page = {item["page"]: item for item in metadata_pages}
    metric_by_page = {item["page"]: item for item in metrics}
    dimension_mismatches: list[dict[str, Any]] = []
    filename_mismatches: list[int] = []
    invalid_dimensions: list[int] = []
    for page in unique_numbers:
        metric = metric_by_page.get(page)
        meta = metadata_by_page.get(page)
        if not metric or metric["width"] <= 0 or metric["height"] <= 0:
            invalid_dimensions.append(page)
            continue
        if meta:
            if meta["png"] != metric["filename"]:
                filename_mismatches.append(page)
            if (
                meta["render_width_pixels"] != metric["width"]
                or meta["render_height_pixels"] != metric["height"]
            ):
                dimension_mismatches.append(
                    {
                        "page": page,
                        "png": [metric["width"], metric["height"]],
                        "metadata": [
                            meta["render_width_pixels"],
                            meta["render_height_pixels"],
                        ],
                    }
                )
    dimension_pairs = sorted({(item["width"], item["height"]) for item in metrics})
    return {
        "actual_page_numbers": unique_numbers,
        "expected_page_count": expected_count,
        "metadata_page_count": len(metadata_pages),
        "contiguous": bool(unique_numbers) and unique_numbers == list(range(1, max(unique_numbers) + 1)),
        "count_matches_expected": expected_count is not None and len(unique_numbers) == expected_count,
        "numbers_match_expected": bool(expected_numbers) and unique_numbers == expected_numbers,
        "metadata_numbers_match": metadata_numbers == unique_numbers,
        "duplicate_page_numbers": sorted(
            {page for page in actual_numbers if actual_numbers.count(page) > 1}
        ),
        "missing_pages": sorted(set(expected_numbers) - set(unique_numbers)),
        "unexpected_pages": sorted(set(unique_numbers) - set(expected_numbers))
        if expected_numbers
        else [],
        "dimension_pairs": [list(pair) for pair in dimension_pairs],
        "uniform_dimensions": len(dimension_pairs) == 1,
        "invalid_dimension_pages": invalid_dimensions,
        "dimension_mismatches": dimension_mismatches,
        "filename_mismatch_pages": filename_mismatches,
    }


def metadata_dimension_audit(
    metadata: dict[str, Any],
    metadata_pages: Sequence[dict[str, Any]],
    expected_count: int | None,
) -> dict[str, Any]:
    groups = metadata.get("media_dimensions")
    errors: list[str] = []
    normalized_groups: list[dict[str, Any]] = []
    if not isinstance(groups, list) or not groups:
        errors.append("media_dimensions is not a non-empty list")
        groups = []
    for index, raw in enumerate(groups, 1):
        if not isinstance(raw, dict):
            errors.append(f"media dimension entry {index} is not an object")
            continue
        try:
            width = float(raw.get("width_points"))
            height = float(raw.get("height_points"))
        except (TypeError, ValueError):
            errors.append(f"media dimension entry {index} has invalid dimensions")
            continue
        count = _integer(raw.get("page_count"))
        if width <= 0 or height <= 0 or not count:
            errors.append(f"media dimension entry {index} is not positive")
            continue
        normalized_groups.append(
            {"width_points": width, "height_points": height, "page_count": count}
        )

    page_group_counts: dict[tuple[float, float], int] = {}
    invalid_page_dimensions: list[int] = []
    for page in metadata_pages:
        try:
            width = float(page["media_width_points"])
            height = float(page["media_height_points"])
        except (TypeError, ValueError):
            invalid_page_dimensions.append(page["page"])
            continue
        if width <= 0 or height <= 0:
            invalid_page_dimensions.append(page["page"])
            continue
        key = (round(width, 4), round(height, 4))
        page_group_counts[key] = page_group_counts.get(key, 0) + 1
    declared_group_counts = {
        (round(item["width_points"], 4), round(item["height_points"], 4)): item[
            "page_count"
        ]
        for item in normalized_groups
    }
    renderer = metadata.get("renderer")
    target_width = (
        _integer(renderer.get("target_width_pixels")) if isinstance(renderer, dict) else None
    )
    width_mismatch_pages = (
        [
            page["page"]
            for page in metadata_pages
            if page["render_width_pixels"] != target_width
        ]
        if target_width is not None
        else []
    )
    declared_count = sum(item["page_count"] for item in normalized_groups)
    valid = (
        not errors
        and not invalid_page_dimensions
        and not width_mismatch_pages
        and expected_count is not None
        and declared_count == expected_count
        and declared_group_counts == page_group_counts
    )
    return {
        "groups": normalized_groups,
        "invalid_page_dimensions": invalid_page_dimensions,
        "declared_page_count": declared_count,
        "declared_count_matches": expected_count is not None
        and declared_count == expected_count,
        "groups_match_pages": declared_group_counts == page_group_counts,
        "target_width_pixels": target_width,
        "target_width_mismatch_pages": width_mismatch_pages,
        "errors": errors,
        "valid": valid,
    }


def metadata_totals_audit(
    metadata: dict[str, Any], metadata_pages: Sequence[dict[str, Any]]
) -> dict[str, Any]:
    totals = metadata.get("totals") if isinstance(metadata.get("totals"), dict) else {}
    fields = (
        "text_char_count",
        "replacement_char_count",
        "control_char_count",
        "unexpected_control_char_count",
        "internal_link_annotation_count",
        "external_link_annotation_count",
        "unclassified_link_annotation_count",
    )
    declared: dict[str, int | None] = {name: _integer(totals.get(name)) for name in fields}
    page_sums = {
        name: sum((page.get(name) or 0) for page in metadata_pages) for name in fields
    }
    mismatches = {
        name: {"declared": declared[name], "page_sum": page_sums[name]}
        for name in fields
        if declared[name] != page_sums[name]
    }
    return {
        "declared": declared,
        "page_sums": page_sums,
        "mismatches": mismatches,
        "valid": bool(metadata_pages)
        and all(value is not None for value in declared.values())
        and not mismatches,
    }


def pdf_link_audit(metadata: dict[str, Any], metadata_pages: Sequence[dict[str, Any]]) -> dict[str, Any]:
    totals = metadata.get("totals") if isinstance(metadata.get("totals"), dict) else {}
    page_internal = sum(item.get("internal_link_annotation_count") or 0 for item in metadata_pages)
    page_external = sum(item.get("external_link_annotation_count") or 0 for item in metadata_pages)
    page_unclassified = sum(
        item.get("unclassified_link_annotation_count") or 0 for item in metadata_pages
    )
    internal_count = _integer(totals.get("internal_link_annotation_count"))
    external_count = _integer(totals.get("external_link_annotation_count"))
    unclassified_count = _integer(totals.get("unclassified_link_annotation_count", 0))
    urls = set()
    if isinstance(metadata.get("external_urls"), list):
        urls.update(str(value) for value in metadata["external_urls"])
    for page in metadata_pages:
        urls.update(page.get("external_urls", []))
    internal_urls = (
        sorted({str(value) for value in metadata.get("internal_urls", [])})
        if isinstance(metadata.get("internal_urls"), list)
        else []
    )
    invalid_urls = sorted(value for value in urls if not valid_external_url(value))
    return {
        "source": "render_metadata.json",
        "internal_annotation_count": internal_count,
        "external_annotation_count": external_count,
        "unclassified_annotation_count": unclassified_count,
        "internal_urls": internal_urls,
        "external_urls": sorted(urls),
        "invalid_external_urls": invalid_urls,
        "page_internal_annotation_count": page_internal,
        "page_external_annotation_count": page_external,
        "page_unclassified_annotation_count": page_unclassified,
        "totals_match_pages": internal_count == page_internal
        and external_count == page_external
        and unclassified_count == page_unclassified,
        "metadata_complete": internal_count is not None
        and external_count is not None
        and unclassified_count is not None,
    }


def hangul_coverage_audit(html_text: str, metadata: dict[str, Any]) -> dict[str, Any]:
    html_points = hangul_codepoints(html_text)
    pdf_points, errors = parse_codepoints(metadata.get("unique_hangul_codepoints"))
    missing = html_points - pdf_points
    extra = pdf_points - html_points
    covered = html_points & pdf_points
    declared_pdf_count = _integer(metadata.get("unique_hangul_codepoint_count"))
    return {
        "html_unique_count": len(html_points),
        "pdf_unique_count": len(pdf_points),
        "covered_unique_count": len(covered),
        "coverage_ratio": round(len(covered) / len(html_points), 6) if html_points else None,
        "html_codepoints": format_codepoints(html_points),
        "pdf_codepoints": format_codepoints(pdf_points),
        "missing_in_pdf": format_codepoints(missing),
        "pdf_only": format_codepoints(extra),
        "declared_pdf_unique_count": declared_pdf_count,
        "declared_count_matches": declared_pdf_count == len(pdf_points),
        "metadata_errors": errors,
    }


def run_audit(args: argparse.Namespace) -> dict[str, Any]:
    pages_dir = Path(args.pages_dir)
    output_dir = Path(args.output_dir)
    pdf_path = Path(args.pdf)
    html_path = Path(args.html)
    output_dir.mkdir(parents=True, exist_ok=True)

    pdf = artifact_record(pdf_path, args.pdf_label or pdf_path.name)
    html = artifact_record(html_path, args.html_label or html_path.name)
    metadata_path = pages_dir / "render_metadata.json"
    render_metadata_record = artifact_record(metadata_path, "render_metadata.json")
    metadata, metadata_errors = load_render_metadata(metadata_path)
    metadata_pages, normalized_metadata_errors = normalize_metadata_pages(metadata)
    metadata_errors.extend(normalized_metadata_errors)

    numbered_paths, invalid_page_filenames = discover_page_paths(pages_dir)
    metrics: list[dict[str, Any]] = []
    page_errors: list[str] = []
    for page, path in numbered_paths:
        try:
            metrics.append(page_metrics(path, page))
        except (OSError, ValueError) as error:
            page_errors.append(f"page {page} ({path.name}): {error}")
    metrics.sort(key=lambda item: item["page"])

    expected_count = _integer(metadata.get("page_count"))
    sequence = page_sequence_audit(numbered_paths, metrics, metadata_pages, expected_count)
    dimension_audit = metadata_dimension_audit(metadata, metadata_pages, expected_count)
    totals_audit = metadata_totals_audit(metadata, metadata_pages)
    contact_sheets, contact_sheet_errors = build_contact_sheets(numbered_paths, output_dir)
    rendered_pages_sha = canonical_rendered_pages_sha256(metrics) if metrics else None

    html_audit: dict[str, Any]
    if html.get("exists"):
        try:
            html_audit = audit_html(html_path, args.expected_figures)
        except (OSError, ValueError) as error:
            html_audit = {"error": str(error), "visible_text": ""}
    else:
        html_audit = {"error": "HTML artifact is missing", "visible_text": ""}

    link_audit = pdf_link_audit(metadata, metadata_pages)
    coverage = hangul_coverage_audit(html_audit.get("visible_text", ""), metadata)
    html_audit.pop("visible_text", None)

    meta_by_page = {item["page"]: item for item in metadata_pages}
    textless_pages = sorted(
        page for page, item in meta_by_page.items() if item.get("text_char_count") == 0
    )
    replacement_pages = sorted(
        page for page, item in meta_by_page.items() if (item.get("replacement_char_count") or 0) > 0
    )
    control_pages = sorted(
        page
        for page, item in meta_by_page.items()
        if (item.get("unexpected_control_char_count") or 0) > 0
    )
    allowed_control_pages = sorted(
        page for page, item in meta_by_page.items() if (item.get("control_char_count") or 0) > 0
    )
    near_blank_pages = [item["page"] for item in metrics if item["ink_ratio"] < 0.002]
    edge_touch_pages = [item["page"] for item in metrics if item["edge_ink_pixels"] > 0]
    overflow_pages = [item["page"] for item in metrics if item["overflow_risk"]]

    input_pdf = metadata.get("input_pdf") if isinstance(metadata.get("input_pdf"), dict) else {}
    input_pdf_matches = bool(
        input_pdf
        and input_pdf.get("bytes") == pdf.get("bytes")
        and input_pdf.get("sha256") == pdf.get("sha256")
    )
    renderer = metadata.get("renderer") if isinstance(metadata.get("renderer"), dict) else {}
    render_metadata_summary = {
        "artifact": render_metadata_record,
        "schema_version": metadata.get("schema_version"),
        "renderer": renderer,
        "pdf_renderer": args.pdf_renderer,
        "page_renderer": args.page_renderer or renderer.get("name"),
        "input_pdf": input_pdf,
        "input_pdf_matches": input_pdf_matches,
        "page_count": expected_count,
        "media_dimensions": metadata.get("media_dimensions", []),
        "totals": metadata.get("totals", {}),
        "dimension_audit": dimension_audit,
        "totals_audit": totals_audit,
        "errors": metadata_errors,
    }

    expected_external_urls = set(html_audit.get("external_urls", []))
    pdf_external_urls = set(link_audit.get("external_urls", []))
    external_urls_missing_from_pdf = sorted(expected_external_urls - pdf_external_urls)
    external_urls_only_in_pdf = sorted(pdf_external_urls - expected_external_urls)
    link_audit["html_external_urls_missing_from_pdf"] = external_urls_missing_from_pdf
    link_audit["pdf_external_urls_missing_from_html"] = external_urls_only_in_pdf

    expected_sheet_count = (len(numbered_paths) + 19) // 20 if numbered_paths else 0
    checks: dict[str, bool] = {
        "pdf_artifact": bool(pdf.get("exists") and pdf.get("bytes")),
        "html_artifact": bool(html.get("exists") and html.get("bytes")),
        "render_metadata": bool(
            render_metadata_record.get("exists")
            and not metadata_errors
            and metadata.get("schema_version") == 1
            and dimension_audit["valid"]
            and totals_audit["valid"]
        ),
        "render_metadata_pdf_binding": input_pdf_matches,
        "rendered_pages_present": bool(numbered_paths and len(metrics) == len(numbered_paths)),
        "rendered_pages_contiguous": bool(sequence["contiguous"] and not invalid_page_filenames),
        "rendered_page_count": bool(
            sequence["count_matches_expected"]
            and sequence["numbers_match_expected"]
            and sequence["metadata_numbers_match"]
        ),
        "rendered_page_dimensions": not sequence["invalid_dimension_pages"]
        and not sequence["dimension_mismatches"]
        and not sequence["filename_mismatch_pages"],
        "page_visual_integrity": not page_errors
        and not near_blank_pages
        and not edge_touch_pages
        and not overflow_pages,
        "contact_sheets": not contact_sheet_errors
        and len(contact_sheets) == expected_sheet_count
        and bool(contact_sheets),
        "pdf_text_and_glyphs": bool(metadata_pages)
        and not textless_pages
        and not replacement_pages
        and not control_pages,
        "html_links": not html_audit.get("unresolved_anchors", [])
        and not html_audit.get("missing_local_targets", [])
        and not html_audit.get("invalid_urls", [])
        and not html_audit.get("bare_unlinked_urls", []),
        "html_images": not html_audit.get("missing_images", [])
        and not html_audit.get("invalid_images", [])
        and not html_audit.get("remote_images", []),
        "html_raw_latex": not html_audit.get("raw_latex_outside_code_style", []),
        "html_figure_count": bool(html_audit.get("figure_count_matches_expected", False)),
        "pdf_links": bool(link_audit["metadata_complete"])
        and bool(link_audit["totals_match_pages"])
        and not link_audit["invalid_external_urls"]
        and not link_audit["unclassified_annotation_count"]
        and not external_urls_missing_from_pdf,
        "hangul_codepoint_coverage": bool(coverage["html_unique_count"])
        and not coverage["missing_in_pdf"]
        and coverage["declared_count_matches"]
        and not coverage["metadata_errors"],
    }
    failed_checks = sorted(name for name, passed in checks.items() if not passed)
    glyph_issue_pages = sorted(set(textless_pages + replacement_pages + control_pages))
    link_failure_details = {
        "html_unresolved_anchors": html_audit.get("unresolved_anchors", []),
        "html_missing_local_targets": html_audit.get("missing_local_targets", []),
        "html_invalid_urls": html_audit.get("invalid_urls", []),
        "html_bare_unlinked_urls": html_audit.get("bare_unlinked_urls", []),
        "pdf_invalid_external_urls": link_audit["invalid_external_urls"],
        "html_external_urls_missing_from_pdf": external_urls_missing_from_pdf,
    }
    link_failures = [
        f"{category}: {value}"
        for category, values in link_failure_details.items()
        for value in values
    ]
    link_failure_count = len(link_failures)

    report: dict[str, Any] = {
        "qa_schema_version": QA_SCHEMA_VERSION,
        "status": "FAIL" if failed_checks else "PASS",
        "checks": checks,
        "failed_checks": failed_checks,
        "failures": failed_checks,
        "pdf": pdf,
        "html": html,
        "pdf_bytes": pdf.get("bytes"),
        "pdf_sha256": pdf.get("sha256"),
        "html_bytes": html.get("bytes"),
        "html_sha256": html.get("sha256"),
        "pages_dir": "ephemeral-render-pages",
        "pages": len(numbered_paths),
        "rendered_pages_sha256": rendered_pages_sha,
        "rendered_pages_hash_contract": "sha256(canonical-json(page,filename,bytes,sha256))",
        "page_sequence": sequence,
        "invalid_page_filenames": invalid_page_filenames,
        "page_errors": page_errors,
        "nearly_blank_pages": near_blank_pages,
        "near_blank_pages": near_blank_pages,
        "edge_touch_pages": edge_touch_pages,
        "overflow_risk_pages": overflow_pages,
        "min_ink_ratio": min((item["ink_ratio"] for item in metrics), default=None),
        "max_ink_ratio": max((item["ink_ratio"] for item in metrics), default=None),
        "textless_pages": textless_pages,
        "replacement_glyph_pages": replacement_pages,
        "control_glyph_pages": control_pages,
        "glyph_issue_pages": glyph_issue_pages,
        "allowed_control_character_pages": allowed_control_pages,
        "page_metrics": metrics,
        "contact_sheets": contact_sheets,
        "contact_sheet_errors": contact_sheet_errors,
        "html_audit": html_audit,
        "pdf_link_audit": link_audit,
        "link_failures": link_failures,
        "link_failure_details": link_failure_details,
        "link_failure_count": link_failure_count,
        "hangul_coverage": coverage,
        "render_metadata": render_metadata_summary,
        "tools": {
            "pillow": PIL.__version__,
            "pdf_renderer": args.pdf_renderer,
            "page_renderer": args.page_renderer or renderer.get("name"),
        },
    }
    return report


def parse_args(argv: Sequence[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("pages_dir", type=Path, help="directory containing page-NNN.png and render_metadata.json")
    parser.add_argument("output_dir", type=Path, help="directory for contact sheets and render_audit.json")
    parser.add_argument("--pdf", required=True, type=Path, help="exact PDF used for the page render")
    parser.add_argument("--html", required=True, type=Path, help="exact HTML source used to create the PDF")
    parser.add_argument("--pdf-label", help="stable human-readable PDF artifact label")
    parser.add_argument("--html-label", help="stable human-readable HTML artifact label")
    parser.add_argument("--pdf-renderer", help="HTML-to-PDF renderer name/version")
    parser.add_argument("--page-renderer", help="PDF-to-PNG renderer name/version")
    parser.add_argument("--expected-figures", type=int, help="required number of HTML figure elements")
    args = parser.parse_args(argv)
    if args.expected_figures is not None and args.expected_figures < 0:
        parser.error("--expected-figures must be non-negative")
    return args


def write_report(report: dict[str, Any], output_dir: Path) -> Path:
    output_dir.mkdir(parents=True, exist_ok=True)
    target = output_dir / "render_audit.json"
    temporary = output_dir / ".render_audit.json.tmp"
    temporary.write_text(
        json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
    )
    temporary.replace(target)
    return target


def main(argv: Sequence[str] | None = None) -> int:
    args = parse_args(argv)
    try:
        report = run_audit(args)
    except Exception as error:  # Preserve a machine-readable failure artifact for unexpected defects.
        report = {
            "qa_schema_version": QA_SCHEMA_VERSION,
            "status": "FAIL",
            "checks": {"audit_runtime": False},
            "failed_checks": ["audit_runtime"],
            "failures": ["audit_runtime"],
            "error": f"{type(error).__name__}: {error}",
        }
    target = write_report(report, Path(args.output_dir))
    summary = {
        "status": report["status"],
        "pages": report.get("pages", 0),
        "failed_checks": report.get("failed_checks", []),
        "report": str(target),
    }
    print(json.dumps(summary, ensure_ascii=False, indent=2))
    return 0 if report["status"] == "PASS" else 1


if __name__ == "__main__":
    raise SystemExit(main())
