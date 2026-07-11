from __future__ import annotations

import json
import sys
from pathlib import Path

from PIL import Image, ImageDraw, ImageFont, ImageOps


def page_metrics(path: Path) -> dict:
    with Image.open(path) as source:
        gray = source.convert("L")
        width, height = gray.size
        ink = gray.point(lambda value: 255 if value < 245 else 0)
        bbox = ink.getbbox()
        histogram = gray.histogram()
        ink_pixels = sum(histogram[:245])
        edge_band = max(3, round(min(width, height) * 0.008))
        edge_pixels = 0
        for crop in (
            gray.crop((0, 0, width, edge_band)),
            gray.crop((0, height - edge_band, width, height)),
            gray.crop((0, 0, edge_band, height)),
            gray.crop((width - edge_band, 0, width, height)),
        ):
            edge_pixels += sum(crop.histogram()[:245])
        return {
            "page": int(path.stem.split("-")[-1]),
            "width": width,
            "height": height,
            "ink_ratio": round(ink_pixels / (width * height), 6),
            "content_bbox": list(bbox) if bbox else None,
            "edge_ink_pixels": edge_pixels,
        }


def make_sheet(paths: list[Path], output: Path, columns: int = 4) -> None:
    thumb_width = 210
    label_height = 24
    page_ratio = 841 / 594
    thumb_height = round(thumb_width * page_ratio)
    rows = (len(paths) + columns - 1) // columns
    sheet = Image.new("RGB", (columns * thumb_width, rows * (thumb_height + label_height)), "#D7DEDC")
    draw = ImageDraw.Draw(sheet)
    font = ImageFont.load_default(size=16)
    for position, path in enumerate(paths):
        row, column = divmod(position, columns)
        x = column * thumb_width
        y = row * (thumb_height + label_height)
        with Image.open(path) as source:
            thumb = ImageOps.contain(source.convert("RGB"), (thumb_width - 8, thumb_height - 8))
        page_x = x + (thumb_width - thumb.width) // 2
        page_y = y + label_height + (thumb_height - thumb.height) // 2
        sheet.paste(thumb, (page_x, page_y))
        draw.text((x + 7, y + 3), f"p.{int(path.stem.split('-')[-1])}", fill="#172321", font=font)
    sheet.save(output, optimize=True)


def main() -> None:
    if len(sys.argv) != 3:
        raise SystemExit("usage: python audit_render.py <pages-dir> <output-dir>")
    pages_dir = Path(sys.argv[1])
    output_dir = Path(sys.argv[2])
    output_dir.mkdir(parents=True, exist_ok=True)
    paths = sorted(pages_dir.glob("page-*.png"))
    if not paths:
        raise SystemExit(f"no rendered pages in {pages_dir}")

    metrics = [page_metrics(path) for path in paths]
    for start in range(0, len(paths), 20):
        batch = paths[start : start + 20]
        make_sheet(batch, output_dir / f"contact-{start + 1:03d}-{start + len(batch):03d}.png")

    nearly_blank = [item["page"] for item in metrics if item["ink_ratio"] < 0.002]
    edge_risk = [item["page"] for item in metrics if item["edge_ink_pixels"] > 0]
    report = {
        "pages": len(paths),
        "nearly_blank_pages": nearly_blank,
        "edge_touch_pages": edge_risk,
        "min_ink_ratio": min(item["ink_ratio"] for item in metrics),
        "max_ink_ratio": max(item["ink_ratio"] for item in metrics),
        "page_metrics": metrics,
    }
    (output_dir / "render_audit.json").write_text(
        json.dumps(report, ensure_ascii=False, indent=2), encoding="utf-8"
    )
    print(json.dumps({key: value for key, value in report.items() if key != "page_metrics"}, indent=2))


if __name__ == "__main__":
    main()
