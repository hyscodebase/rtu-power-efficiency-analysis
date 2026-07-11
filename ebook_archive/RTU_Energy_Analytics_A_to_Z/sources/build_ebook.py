from __future__ import annotations

import base64
import hashlib
import html
import json
import re
from datetime import date
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
SOURCE_DIR = ROOT / "sources"
FIGURE_DIR = ROOT / "figures"
EDITION_DIR = ROOT / "editions"
VERSION = "1.0"
BOOK_STEM = f"RTU_Energy_Analytics_A_to_Z_KO_v{VERSION}"

SOURCE_FILES = [
    "front_matter.md",
    "part_1_electrical_and_rtu_basics.md",
    "part_2_data_eda_statistics.md",
    "part_3_detection_case_study.md",
    "part_4_workbook_appendices.md",
]

FIGURE_AFTER_CHAPTER = {
    12: [
        ("01_rows_by_equipment.png", "13개 설비의 행 수가 동일함을 보여 주는 전수 집계 결과"),
    ],
    16: [
        ("02_core_distributions.png", "유효전력, 두 역률 정의, 전류 불평형의 균형 표본 분포"),
    ],
    19: [
        ("03_meter_consistency.png", "유효전력의 P-VI 관계와 두 역률 정의의 불일치"),
    ],
    23: [
        ("04_equipment_exposure.png", "설비별 저역률·저전압 노출과 전기 품질 비교"),
    ],
    25: [
        ("06_top_risk_windows.png", "복합 진단 위험 점수가 높은 15분 window"),
    ],
    27: [
        ("05_monthly_anomaly_exposure.png", "13·15·17번 설비의 월별 이상 노출률"),
        ("07_daily_trends.png", "일별 유효전력과 VI 가중 PF의 설비 중앙값·사분위 범위"),
    ],
}


def image_data_uri(path: Path) -> str:
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def slugify(text: str, index: int) -> str:
    base = re.sub(r"[^0-9A-Za-z가-힣]+", "-", text).strip("-").lower()
    return f"{base or 'section'}-{index}"


def extract_braced(text: str, start: int) -> tuple[str, int] | None:
    if start >= len(text) or text[start] != "{":
        return None
    depth = 0
    for index in range(start, len(text)):
        if text[index] == "{":
            depth += 1
        elif text[index] == "}":
            depth -= 1
            if depth == 0:
                return text[start + 1 : index], index + 1
    return None


def replace_fractions(text: str) -> str:
    search_from = 0
    while True:
        command_at = text.find(r"\frac", search_from)
        if command_at < 0:
            return text
        cursor = command_at + len(r"\frac")
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
        numerator = extract_braced(text, cursor)
        if numerator is None:
            search_from = cursor
            continue
        denominator_at = numerator[1]
        while denominator_at < len(text) and text[denominator_at].isspace():
            denominator_at += 1
        denominator = extract_braced(text, denominator_at)
        if denominator is None:
            search_from = denominator_at
            continue
        readable = f"({clean_latex(numerator[0])}) / ({clean_latex(denominator[0])})"
        text = text[:command_at] + readable + text[denominator[1] :]
        search_from = command_at + len(readable)


def replace_square_roots(text: str) -> str:
    search_from = 0
    while True:
        command_at = text.find(r"\sqrt", search_from)
        if command_at < 0:
            return text
        cursor = command_at + len(r"\sqrt")
        while cursor < len(text) and text[cursor].isspace():
            cursor += 1
        radicand = extract_braced(text, cursor)
        if radicand is None:
            text = text[:command_at] + "√" + text[cursor:]
            search_from = command_at + 1
            continue
        readable = f"√({clean_latex(radicand[0])})"
        text = text[:command_at] + readable + text[radicand[1] :]
        search_from = command_at + len(readable)


def clean_latex(value: str) -> str:
    text = value.strip().replace("{,}", ",")
    for _ in range(8):
        updated = re.sub(r"\\text\{([^{}]+)\}", r"\1", text)
        if updated == text:
            break
        text = updated
    text = replace_fractions(text)
    text = replace_square_roots(text)
    replacements = {
        r"\times": "×",
        r"\cdot": "·",
        r"\approx": "≈",
        r"\sqrt": "√",
        r"\sum": "Σ",
        r"\eta": "η",
        r"\phi": "φ",
        r"\pi": "π",
        r"\sin": " sin",
        r"\int": " ∫",
        r"\max": "max",
        r"\left": "",
        r"\right": "",
        r"\qquad": "    ",
        r"\quad": "  ",
        r"\,": " ",
        r"\%": "%",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    text = text.replace("^2", "²").replace("^3", "³")
    text = re.sub(r"_\{([^{}]+)\}", r"_\1", text)
    text = text.replace("{", "").replace("}", "")
    return text


def inline_markup(value: str) -> str:
    protected: list[str] = []

    def protect(fragment: str) -> str:
        protected.append(fragment)
        return f"\x00{len(protected) - 1}\x00"

    def image_repl(match: re.Match[str]) -> str:
        alt, raw_path = match.group(1), match.group(2)
        path = (SOURCE_DIR / raw_path).resolve()
        if path.exists() and path.suffix.lower() in {".png", ".jpg", ".jpeg"}:
            src = image_data_uri(path)
            return protect(
                f'<figure><img src="{src}" alt="{html.escape(alt)}">'
                f'<figcaption>{html.escape(alt)}</figcaption></figure>'
            )
        return protect(f'<span class="missing-image">[그림: {html.escape(alt)}]</span>')

    value = re.sub(r"!\[([^]]*)\]\(([^)]+)\)", image_repl, value)

    def code_repl(match: re.Match[str]) -> str:
        return protect(f"<code>{html.escape(match.group(1))}</code>")

    value = re.sub(r"`([^`]+)`", code_repl, value)
    value = html.escape(value)

    def link_repl(match: re.Match[str]) -> str:
        label = match.group(1)
        url = match.group(2)
        safe_url = html.escape(url, quote=True)
        return f'<a href="{safe_url}">{label}</a>'

    value = re.sub(r"\[([^]]+)\]\((https?://[^)]+)\)", link_repl, value)
    value = re.sub(r"&lt;(https?://[^&]+)&gt;", r'<a href="\1">\1</a>', value)
    value = re.sub(r"\*\*([^*]+)\*\*", r"<strong>\1</strong>", value)
    value = re.sub(r"(?<!\*)\*([^*]+)\*(?!\*)", r"<em>\1</em>", value)
    value = re.sub(r"~~([^~]+)~~", r"<s>\1</s>", value)

    for index, fragment in enumerate(protected):
        value = value.replace(f"\x00{index}\x00", fragment)
    return value


def split_table_row(line: str) -> list[str]:
    return [cell.strip() for cell in line.strip().strip("|").split("|")]


def is_table_separator(line: str) -> bool:
    cells = split_table_row(line)
    return bool(cells) and all(re.fullmatch(r":?-{3,}:?", cell) for cell in cells)


def figure_html(filename: str, caption: str, figure_number: int) -> str:
    src = image_data_uri(FIGURE_DIR / filename)
    return (
        '<figure class="book-figure">'
        f'<img src="{src}" alt="{html.escape(caption)}">'
        f'<figcaption>그림 {figure_number}. {html.escape(caption)}</figcaption>'
        '</figure>'
    )


def parse_markdown(markdown: str) -> tuple[str, list[dict]]:
    lines = markdown.splitlines()
    headings: list[dict] = []
    heading_by_line: dict[int, dict] = {}
    heading_index = 0

    in_fence = False
    for line_no, line in enumerate(lines):
        if line.startswith("```"):
            in_fence = not in_fence
            continue
        if in_fence:
            continue
        match = re.match(r"^(#{1,3})\s+(.+?)\s*$", line)
        if match:
            heading_index += 1
            level = len(match.group(1))
            title = re.sub(r"[*`_]", "", match.group(2)).strip()
            item = {
                "level": level,
                "title": title,
                "id": slugify(title, heading_index),
            }
            headings.append(item)
            heading_by_line[line_no] = item

    output: list[str] = []
    paragraph: list[str] = []
    list_type: str | None = None
    list_items: list[str] = []
    figure_number = 0

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            text = " ".join(item.strip() for item in paragraph)
            output.append(f"<p>{inline_markup(text)}</p>")
            paragraph = []

    def flush_list() -> None:
        nonlocal list_type, list_items
        if list_items:
            tag = "ol" if list_type == "ol" else "ul"
            items = "".join(f"<li>{inline_markup(item)}</li>" for item in list_items)
            output.append(f"<{tag}>{items}</{tag}>")
        list_type = None
        list_items = []

    index = 0
    while index < len(lines):
        line = lines[index]

        if not line.strip():
            flush_paragraph()
            flush_list()
            index += 1
            continue

        if line.startswith("```"):
            flush_paragraph()
            flush_list()
            language = line[3:].strip()
            code_lines: list[str] = []
            index += 1
            while index < len(lines) and not lines[index].startswith("```"):
                code_lines.append(lines[index])
                index += 1
            output.append(
                f'<pre data-language="{html.escape(language)}"><code>'
                f'{html.escape(chr(10).join(code_lines))}</code></pre>'
            )
            index += 1
            continue

        if line.strip() == r"\[":
            flush_paragraph()
            flush_list()
            math_lines: list[str] = []
            index += 1
            while index < len(lines) and lines[index].strip() != r"\]":
                math_lines.append(lines[index])
                index += 1
            readable = clean_latex(" ".join(math_lines))
            output.append(f'<div class="equation">{html.escape(readable)}</div>')
            index += 1
            continue

        heading = heading_by_line.get(index)
        if heading:
            flush_paragraph()
            flush_list()
            level = heading["level"]
            title = heading["title"]
            classes = []
            chapter_match = re.match(r"^(?:제)?(\d+)장\.", title)
            if level == 1:
                classes.append("part-heading")
            if chapter_match:
                classes.append("chapter-heading")
            elif re.match(r"^실습\s+\d+\.", title):
                classes.append("exercise-heading")
            class_attr = f' class="{" ".join(classes)}"' if classes else ""
            output.append(
                f'<h{level} id="{heading["id"]}"{class_attr}>{inline_markup(title)}</h{level}>'
            )
            if chapter_match:
                chapter_number = int(chapter_match.group(1))
                for filename, caption in FIGURE_AFTER_CHAPTER.get(chapter_number, []):
                    figure_number += 1
                    output.append(figure_html(filename, caption, figure_number))
            index += 1
            continue

        if index + 1 < len(lines) and line.lstrip().startswith("|") and is_table_separator(lines[index + 1]):
            flush_paragraph()
            flush_list()
            headers = split_table_row(line)
            index += 2
            rows: list[list[str]] = []
            while index < len(lines) and lines[index].lstrip().startswith("|"):
                rows.append(split_table_row(lines[index]))
                index += 1
            thead = "".join(f'<th scope="col">{inline_markup(cell)}</th>' for cell in headers)
            body_rows = []
            for row in rows:
                padded = row + [""] * (len(headers) - len(row))
                body_rows.append(
                    "<tr>" + "".join(f"<td>{inline_markup(cell)}</td>" for cell in padded[: len(headers)]) + "</tr>"
                )
            output.append(
                '<div class="table-wrap"><table><thead><tr>' + thead + '</tr></thead><tbody>'
                + "".join(body_rows) + "</tbody></table></div>"
            )
            continue

        if line.startswith(">"):
            flush_paragraph()
            flush_list()
            quote_lines = []
            while index < len(lines) and lines[index].startswith(">"):
                quote_lines.append(lines[index][1:].strip())
                index += 1
            label = "핵심 개념"
            quote_text = " ".join(quote_lines)
            if "주의" in quote_text or "해석" in quote_text:
                label = "해석 주의"
            output.append(
                f'<aside class="callout"><span class="callout-label">{label}</span>'
                f'<p>{inline_markup(quote_text)}</p></aside>'
            )
            continue

        bullet = re.match(r"^\s*[-+*]\s+(.+)$", line)
        numbered = re.match(r"^\s*\d+[.)]\s+(.+)$", line)
        if bullet or numbered:
            flush_paragraph()
            desired = "ol" if numbered else "ul"
            if list_type and list_type != desired:
                flush_list()
            list_type = desired
            list_items.append((numbered or bullet).group(1))
            index += 1
            continue

        if re.fullmatch(r"\s*---+\s*", line):
            flush_paragraph()
            flush_list()
            output.append('<hr class="section-rule">')
            index += 1
            continue

        paragraph.append(line)
        index += 1

    flush_paragraph()
    flush_list()
    return "\n".join(output), headings


def build_toc(headings: list[dict]) -> str:
    rows = []
    for heading in headings:
        if heading["level"] > 2:
            continue
        title = heading["title"]
        if title == "들어가는 글":
            continue
        css_class = "toc-part" if heading["level"] == 1 else "toc-chapter"
        rows.append(
            f'<li class="{css_class}"><a href="#{heading["id"]}">{html.escape(title)}</a></li>'
        )
    return '<nav class="toc-page"><h1>목차</h1><ol>' + "".join(rows) + "</ol></nav>"


def html_template(body_html: str, toc_html: str) -> str:
    cover_image = image_data_uri(FIGURE_DIR / "03_meter_consistency.png")
    css = r"""
    @font-face { font-family: Pretendard; src: url('../fonts/Pretendard-Regular.ttf'); font-weight: 400; }
    @font-face { font-family: Pretendard; src: url('../fonts/Pretendard-SemiBold.ttf'); font-weight: 600; }
    @font-face { font-family: Pretendard; src: url('../fonts/Pretendard-Bold.ttf'); font-weight: 700; }
    @page {
      size: A4;
      margin: 17mm 18mm 20mm 18mm;
      @top-left { content: "RTU 전력 데이터 분석 A to Z"; font: 8pt Pretendard; color: #526166; }
      @top-right { content: string(chapter); font: 8pt Pretendard; color: #526166; }
      @bottom-center { content: counter(page); font: 8pt Pretendard; color: #526166; }
    }
    @page cover { margin: 0; @top-left { content: none; } @top-right { content: none; } @bottom-center { content: none; } }
    @page toc { margin: 17mm 18mm 20mm 18mm; @top-left { content: "목차"; } @top-right { content: none; } }
    :root {
      --ink: #182326; --muted: #526166; --teal: #0F6B66; --amber: #C28219;
      --red: #A7463A; --surface: #F3F6F5; --border: #D6DEDB; --white: #FFFFFF;
    }
    * { box-sizing: border-box; }
    html { font-family: Pretendard, "Apple SD Gothic Neo", sans-serif; color: var(--ink); }
    body { margin: 0; font-size: 10.5pt; line-height: 1.62; letter-spacing: 0; word-break: keep-all; overflow-wrap: break-word; }
    .cover { page: cover; height: 297mm; padding: 28mm 24mm 22mm; display: flex; flex-direction: column; background: #fff; }
    .cover-kicker { color: var(--teal); font-size: 10pt; font-weight: 700; text-transform: uppercase; margin-top: 8mm; }
    .cover h1 { font-size: 31pt; line-height: 1.18; margin: 12mm 0 5mm; color: #132B2A; letter-spacing: 0; }
    .cover .subtitle { font-size: 15pt; line-height: 1.5; color: var(--muted); max-width: 150mm; }
    .cover .signal { margin-top: 22mm; border-top: 3px solid var(--teal); padding-top: 8mm; }
    .cover .signal img { display: block; width: 100%; height: 86mm; object-fit: cover; object-position: center; }
    .cover .meta { margin-top: auto; display: flex; justify-content: space-between; align-items: end; color: var(--muted); font-size: 9.5pt; border-top: 1px solid var(--border); padding-top: 5mm; }
    .edition-note { break-after: page; padding-top: 12mm; }
    .edition-note h2 { color: var(--teal); }
    .toc-page { page: toc; break-before: page; break-after: page; }
    .toc-page h1 { margin-top: 0; }
    .toc-page ol { list-style: none; margin: 0; padding: 0; column-count: 2; column-gap: 10mm; }
    .toc-page li { break-inside: avoid; margin: 0 0 2.5mm; }
    .toc-page a { color: var(--ink); text-decoration: none; }
    .toc-part { font-weight: 700; color: var(--teal); margin-top: 4mm !important; }
    .toc-chapter { padding-left: 4mm; font-size: 9pt; }
    main { counter-reset: figure; }
    h1, h2, h3 { font-family: Pretendard, sans-serif; letter-spacing: 0; break-after: avoid; }
    h1 { font-size: 22pt; line-height: 1.25; color: #143D3A; margin: 0 0 8mm; padding-bottom: 3mm; border-bottom: 2px solid var(--teal); }
    h1.part-heading { break-before: page; padding-top: 10mm; }
    h2 { font-size: 15pt; line-height: 1.35; color: var(--teal); margin: 7mm 0 3mm; string-set: chapter content(); }
    h2.chapter-heading { break-before: page; padding-top: 6mm; }
    h2.exercise-heading { margin-top: 10mm; padding-top: 4mm; border-top: 1px solid var(--border); }
    h3 { font-size: 12.5pt; line-height: 1.4; color: #294B49; margin: 5mm 0 2mm; }
    p { margin: 0 0 3.2mm; orphans: 3; widows: 3; }
    strong { font-weight: 700; color: #102E2C; }
    a { color: var(--teal); text-decoration: underline; text-decoration-thickness: .5px; }
    ul, ol { margin: 1mm 0 4mm 5.5mm; padding-left: 5mm; }
    h3 + ul, h3 + ol { break-inside: avoid; }
    li { margin-bottom: 1.4mm; }
    code { font-family: Menlo, Consolas, monospace; font-size: .9em; background: #EEF2F1; padding: .2em .35em; border-radius: 2px; word-break: break-all; }
    pre { font-family: Menlo, Consolas, monospace; font-size: 8.5pt; line-height: 1.5; background: #162826; color: #F3F6F5; padding: 4mm; border-left: 3px solid #4EA69E; white-space: pre-wrap; overflow-wrap: anywhere; break-inside: avoid; margin: 3mm 0 5mm; }
    pre code { color: inherit; background: none; padding: 0; }
    .equation { text-align: center; font-family: Menlo, Consolas, monospace; font-size: 10pt; background: var(--surface); border: 1px solid var(--border); padding: 3mm 4mm; margin: 3mm 8mm 5mm; break-inside: avoid; }
    .callout { background: #EEF5F4; border-left: 4px solid var(--teal); padding: 3.5mm 4mm; margin: 4mm 0 5mm; break-inside: avoid; }
    .callout-label { display: block; color: var(--teal); font-size: 8.5pt; font-weight: 700; margin-bottom: 1.5mm; }
    .callout p { margin: 0; }
    .section-rule { border: 0; border-top: 1px solid var(--border); margin: 7mm 0; }
    .table-wrap { margin: 3mm 0 6mm; break-inside: avoid; }
    table { width: 100%; border-collapse: collapse; table-layout: auto; font-size: 8.7pt; line-height: 1.4; }
    thead { display: table-header-group; }
    tr { break-inside: avoid; }
    th { text-align: left; background: #E8F0EE; color: #173D3A; font-weight: 700; border-top: 1px solid #9FB9B5; border-bottom: 1px solid #9FB9B5; padding: 2.2mm 2mm; }
    td { vertical-align: middle; border-bottom: 1px solid var(--border); padding: 2mm; }
    td:nth-child(n+2) { font-variant-numeric: tabular-nums; }
    figure { margin: 5mm 0 7mm; break-inside: avoid; }
    figure img { display: block; max-width: 100%; max-height: 165mm; margin: 0 auto; object-fit: contain; }
    figcaption { font-size: 8.5pt; line-height: 1.45; color: var(--muted); text-align: center; margin-top: 2mm; }
    .book-figure { padding: 2mm; border: 1px solid var(--border); background: #fff; }
    .missing-image { color: var(--red); font-weight: 700; }
    .references a { overflow-wrap: anywhere; }
    @media print {
      a { color: inherit; }
      h1, h2, h3, figure, table, pre, .callout { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
    }
    """

    cover = f"""
    <section class="cover">
      <div class="cover-kicker">Korean Technical Study Edition · Version {VERSION}</div>
      <h1>RTU 전력 데이터 분석 A to Z</h1>
      <div class="subtitle">전기 기초부터 3,369만 행 EDA, 전력 품질 진단, 강건 이상 탐지, 현장 검증까지</div>
      <div class="signal"><img src="{cover_image}" alt="RTU 계측 일관성 분석 그래프"></div>
      <div class="meta"><span>학습용 종합 전자책</span><span>{date.today().isoformat()}</span></div>
    </section>
    <section class="edition-note">
      <h2>판권 및 사용 안내</h2>
      <p>이 전자책은 워크스페이스의 RTU 분석 프로젝트를 학습 목적으로 재구성한 자료다. 프로젝트의 임계값과 점수는 현장 표준이나 규제 기준이 아니며, 실제 설비 조치 전에는 계측기 사양·단선도·운전 조건·독립 계측 결과를 확인해야 한다.</p>
      <p><strong>버전:</strong> {VERSION} &nbsp; <strong>원본:</strong> RTU_Power_Efficiency_Analysis.ipynb &nbsp; <strong>언어:</strong> 한국어</p>
    </section>
    """

    return f"""<!doctype html>
    <html lang="ko"><head><meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>RTU 전력 데이터 분석 A to Z</title>
    <style>{css}</style></head>
    <body>{cover}{toc_html}<main>{body_html}</main></body></html>"""


def main() -> None:
    missing = [name for name in SOURCE_FILES if not (SOURCE_DIR / name).exists()]
    if missing:
        raise FileNotFoundError(f"Missing source files: {missing}")

    markdown_parts = [
        (SOURCE_DIR / name).read_text(encoding="utf-8").strip()
        for name in SOURCE_FILES
    ]
    master_markdown = "\n\n---\n\n".join(markdown_parts) + "\n"
    body_html, headings = parse_markdown(master_markdown)
    toc_html = build_toc(headings)
    rendered_html = html_template(body_html, toc_html)

    markdown_path = SOURCE_DIR / f"{BOOK_STEM}.md"
    html_path = SOURCE_DIR / f"{BOOK_STEM}.html"
    markdown_path.write_text(master_markdown, encoding="utf-8")
    html_path.write_text(rendered_html, encoding="utf-8")

    pdf_path = EDITION_DIR / f"{BOOK_STEM}.pdf"
    manifest = {
        "title": "RTU 전력 데이터 분석 A to Z",
        "version": VERSION,
        "language": "ko",
        "build_date": date.today().isoformat(),
        "source_files": SOURCE_FILES,
        "source_markdown": markdown_path.name,
        "source_html": html_path.name,
        "figures": sorted(path.name for path in FIGURE_DIR.glob("*.png")),
        "chapters": sum(1 for item in headings if re.match(r"^(?:제)?\d+장\.", item["title"])),
        "exercises": sum(1 for item in headings if re.match(r"^실습\s+\d+\.", item["title"])),
        "character_count": len(master_markdown),
        "pdf": str(pdf_path.relative_to(ROOT)),
    }
    if pdf_path.exists():
        manifest["pdf_bytes"] = pdf_path.stat().st_size
        manifest["pdf_sha256"] = hashlib.sha256(pdf_path.read_bytes()).hexdigest()

    qa_path = ROOT / "qa" / "render_audit.json"
    if qa_path.exists():
        qa_report = json.loads(qa_path.read_text(encoding="utf-8"))
        manifest["pdf_pages"] = qa_report.get("pages")
        manifest["qa"] = {
            "nearly_blank_pages": qa_report.get("nearly_blank_pages", []),
            "edge_touch_pages": qa_report.get("edge_touch_pages", []),
            "min_ink_ratio": qa_report.get("min_ink_ratio"),
            "max_ink_ratio": qa_report.get("max_ink_ratio"),
        }
    (ROOT / "manifest.json").write_text(
        json.dumps(manifest, ensure_ascii=False, indent=2),
        encoding="utf-8",
    )
    print(json.dumps(manifest, ensure_ascii=False, indent=2))


if __name__ == "__main__":
    main()
