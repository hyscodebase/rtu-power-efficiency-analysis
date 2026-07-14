from __future__ import annotations

import argparse
import base64
import fcntl
import hashlib
import html
import json
import os
import platform
import re
import shutil
import subprocess
import sys
import tempfile
from contextlib import contextmanager
from datetime import date, datetime, timezone
from pathlib import Path


ROOT = Path(__file__).resolve().parents[1]
PROJECT_ROOT = ROOT.parents[1]
SOURCE_DIR = ROOT / "sources"
FIGURE_DIR = ROOT / "figures"
EDITION_DIR = ROOT / "editions"
QA_DIR = ROOT / "qa"
CONTACT_SHEET_DIR = QA_DIR / "contact_sheets"
RENDER_METADATA_PATH = QA_DIR / "render_metadata.json"
CANONICAL_FIGURE_DIR = PROJECT_ROOT / "rtu_efficiency_outputs" / "figures"
TMP_PDF_DIR = PROJECT_ROOT / "tmp" / "pdfs"
VERSION = "1.0"
BOOK_STEM = f"RTU_Energy_Analytics_A_to_Z_KO_v{VERSION}"
MANIFEST_SCHEMA_VERSION = 2
PIPELINE_VERSION = "ebook-pipeline-v2"

SOURCE_FILES = [
    "front_matter.md",
    "part_1_electrical_and_rtu_basics.md",
    "part_2_data_eda_statistics.md",
    "part_3_detection_case_study.md",
    "part_4_workbook_appendices.md",
]

FIGURE_FILES = [
    "01_rows_by_equipment.png",
    "02_core_distributions.png",
    "03_meter_consistency.png",
    "04_equipment_exposure.png",
    "05_monthly_anomaly_exposure.png",
    "06_top_risk_windows.png",
    "07_daily_trends.png",
]
FONT_FILES = [
    "Pretendard-Regular.ttf",
    "Pretendard-SemiBold.ttf",
    "Pretendard-Bold.ttf",
    "LICENSE-Pretendard.txt",
]
CHROME_CANDIDATES = [
    Path("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"),
    Path("/Applications/Chromium.app/Contents/MacOS/Chromium"),
    Path("/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge"),
]
CONTACT_SHEET_PATTERN = re.compile(r"^contact-\d{3}-\d{3}\.png$")


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for block in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


@contextmanager
def build_lock():
    """Serialize build, verification, and visual-approval operations."""

    TMP_PDF_DIR.mkdir(parents=True, exist_ok=True)
    lock_path = TMP_PDF_DIR / "ebook-build.lock"
    with lock_path.open("a+", encoding="utf-8") as stream:
        try:
            fcntl.flock(stream.fileno(), fcntl.LOCK_EX | fcntl.LOCK_NB)
        except BlockingIOError as error:
            raise RuntimeError("another ebook build or approval is already running") from error
        try:
            yield
        finally:
            fcntl.flock(stream.fileno(), fcntl.LOCK_UN)


def artifact_record(path: Path, *, base: Path = ROOT) -> dict:
    try:
        name = path.relative_to(base).as_posix()
    except ValueError:
        name = str(path)
    return {
        "path": name,
        "bytes": path.stat().st_size,
        "sha256": sha256_file(path),
    }


def canonical_contact_sheet_paths(directory: Path) -> list[Path]:
    return sorted(
        path
        for path in directory.glob("contact-*.png")
        if CONTACT_SHEET_PATTERN.fullmatch(path.name)
    )


def canonical_fingerprint(payload: dict) -> str:
    encoded = json.dumps(
        payload,
        ensure_ascii=False,
        sort_keys=True,
        separators=(",", ":"),
    ).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()


def image_data_uri(path: Path) -> str:
    mime = "image/png" if path.suffix.lower() == ".png" else "image/jpeg"
    encoded = base64.b64encode(path.read_bytes()).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def resolve_image_path(raw_path: str) -> Path:
    """Resolve book figures from the canonical analysis output before promotion."""

    candidate = (SOURCE_DIR / raw_path).resolve()
    try:
        relative_figure = candidate.relative_to(FIGURE_DIR.resolve())
    except ValueError as error:
        raise ValueError(f"ebook image is outside the approved figure directory: {raw_path}") from error
    if relative_figure.as_posix() not in FIGURE_FILES:
        raise ValueError(f"ebook image is not declared in FIGURE_FILES: {raw_path}")
    canonical = CANONICAL_FIGURE_DIR / relative_figure
    if not canonical.is_file():
        raise FileNotFoundError(f"missing canonical ebook figure: {canonical}")
    return canonical


def slugify(text: str, index: int) -> str:
    del text
    # Short ASCII destinations avoid long percent-encoded PDF name tokens that
    # trigger compatibility warnings in several PDF readers.
    return f"section-{index:03d}"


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
        r"\;": " ",
        r"\,": " ",
        r"\%": "%",
    }
    for old, new in replacements.items():
        text = text.replace(old, new)
    text = text.replace("^2", "²").replace("^3", "³")
    text = re.sub(r"_\{([^{}]+)\}", r"_\1", text)
    text = text.replace("{", "").replace("}", "")
    return text


class MathMLParser:
    """Convert the deliberately small display-math subset used by this book.

    This parser is intentionally fail-closed. A new LaTeX command must receive
    an explicit native-MathML mapping before a release build can accept it.
    """

    SPACING_COMMANDS = {
        ",": "0.2em",
        ";": "0.35em",
        "quad": "1em",
        "qquad": "2em",
    }
    SYMBOL_COMMANDS = {
        "approx": ("mo", "≈"),
        "cdot": ("mo", "·"),
        "eta": ("mi", "η"),
        "int": ("mo", "∫"),
        "phi": ("mi", "φ"),
        "pi": ("mi", "π"),
        "sum": ("mo", "∑"),
        "times": ("mo", "×"),
    }
    NAMED_OPERATORS = frozenset({"max", "sin"})
    OPERATOR_CHARS = frozenset("=+-×·≈/(),[]|%<>")

    def __init__(self, source: str):
        self.source = source
        self.position = 0

    def parse(self) -> str:
        nodes = self._parse_sequence(stop_at_brace=False)
        if self.position != len(self.source):
            raise ValueError(f"unexpected math input at offset {self.position}")
        if not nodes:
            raise ValueError("display math cannot be empty")
        return "".join(nodes)

    def _skip_whitespace(self) -> None:
        while self.position < len(self.source) and self.source[self.position].isspace():
            self.position += 1

    def _parse_sequence(self, *, stop_at_brace: bool) -> list[str]:
        nodes: list[str] = []
        while self.position < len(self.source):
            if self.source[self.position] == "}":
                if stop_at_brace:
                    return nodes
                raise ValueError(f"unexpected closing brace at offset {self.position}")
            if self.source[self.position].isspace():
                self._skip_whitespace()
                continue
            atom = self._parse_atom()
            if atom is None:  # \left and \right are sizing hints only.
                continue
            subscript: str | None = None
            superscript: str | None = None
            while True:
                self._skip_whitespace()
                if self.position >= len(self.source) or self.source[self.position] not in "_^":
                    break
                marker = self.source[self.position]
                self.position += 1
                script = self._parse_script_argument()
                if marker == "_":
                    if subscript is not None:
                        raise ValueError("duplicate subscript in display math")
                    subscript = script
                else:
                    if superscript is not None:
                        raise ValueError("duplicate superscript in display math")
                    superscript = script
            if subscript is not None and superscript is not None:
                atom = f"<msubsup>{atom}{subscript}{superscript}</msubsup>"
            elif subscript is not None:
                atom = f"<msub>{atom}{subscript}</msub>"
            elif superscript is not None:
                atom = f"<msup>{atom}{superscript}</msup>"
            nodes.append(atom)
        if stop_at_brace:
            raise ValueError("unclosed brace in display math")
        return nodes

    def _parse_script_argument(self) -> str:
        self._skip_whitespace()
        if self.position >= len(self.source):
            raise ValueError("missing display-math script argument")
        if self.source[self.position] == "{":
            return self._parse_group()
        atom = self._parse_atom()
        if atom is None:
            raise ValueError("invalid display-math script argument")
        return atom

    def _parse_group(self) -> str:
        if self.position >= len(self.source) or self.source[self.position] != "{":
            raise ValueError(f"expected opening brace at offset {self.position}")
        self.position += 1
        nodes = self._parse_sequence(stop_at_brace=True)
        if self.position >= len(self.source) or self.source[self.position] != "}":
            raise ValueError("unclosed brace in display math")
        self.position += 1
        return f"<mrow>{''.join(nodes)}</mrow>"

    def _parse_raw_text_group(self, command: str) -> str:
        self._skip_whitespace()
        extracted = extract_braced(self.source, self.position)
        if extracted is None:
            raise ValueError(f"\\{command} requires a braced argument")
        value, self.position = extracted
        return f"<mtext>{html.escape(value)}</mtext>"

    def _parse_required_group(self, command: str) -> str:
        self._skip_whitespace()
        if self.position >= len(self.source) or self.source[self.position] != "{":
            raise ValueError(f"\\{command} requires a braced argument")
        return self._parse_group()

    def _parse_command(self) -> str | None:
        self.position += 1
        if self.position >= len(self.source):
            raise ValueError("trailing backslash in display math")
        match = re.match(r"[A-Za-z]+", self.source[self.position :])
        if match:
            command = match.group(0)
            self.position += len(command)
        else:
            command = self.source[self.position]
            self.position += 1

        if command in {"left", "right"}:
            return None
        if command in self.SPACING_COMMANDS:
            return f'<mspace width="{self.SPACING_COMMANDS[command]}"/>'
        if command == "%":
            return "<mo>%</mo>"
        if command == "text":
            return self._parse_raw_text_group(command)
        if command == "frac":
            numerator = self._parse_required_group(command)
            denominator = self._parse_required_group(command)
            return f"<mfrac>{numerator}{denominator}</mfrac>"
        if command == "sqrt":
            self._skip_whitespace()
            if self.position >= len(self.source):
                raise ValueError("\\sqrt requires an argument")
            radicand = (
                self._parse_group()
                if self.source[self.position] == "{"
                else self._parse_atom()
            )
            if radicand is None:
                raise ValueError("invalid \\sqrt argument")
            return f"<msqrt>{radicand}</msqrt>"
        if command in self.NAMED_OPERATORS:
            return f'<mi mathvariant="normal">{command}</mi>'
        if command in self.SYMBOL_COMMANDS:
            tag, value = self.SYMBOL_COMMANDS[command]
            return f"<{tag}>{value}</{tag}>"
        raise ValueError(f"unsupported display-math command: \\{command}")

    def _parse_atom(self) -> str | None:
        if self.position >= len(self.source):
            raise ValueError("missing display-math atom")
        char = self.source[self.position]
        if char == "{":
            return self._parse_group()
        if char == "\\":
            return self._parse_command()
        if char in "_^":
            raise ValueError(f"script marker has no base at offset {self.position}")

        number = re.match(r"\d+(?:\.\d+)?", self.source[self.position :])
        if number:
            value = number.group(0)
            self.position += len(value)
            return f"<mn>{value}</mn>"

        identifier = re.match(r"[A-Za-z]+", self.source[self.position :])
        if identifier:
            value = identifier.group(0)
            self.position += len(value)
            return f"<mi>{value}</mi>"

        self.position += 1
        escaped = html.escape(char)
        if char in self.OPERATOR_CHARS or char in {".", ",", ":"}:
            return f"<mo>{escaped}</mo>"
        if char.isalpha():
            return f"<mi>{escaped}</mi>"
        return f"<mtext>{escaped}</mtext>"


def mathml_from_latex(value: str) -> str:
    source = value.strip()
    readable = clean_latex(source)
    mathml = MathMLParser(source).parse()
    return (
        '<math xmlns="http://www.w3.org/1998/Math/MathML" display="block" '
        f'aria-label="{html.escape(readable, quote=True)}"><mrow>{mathml}</mrow></math>'
    )


FORMULA_TEXT_SIGNAL = re.compile(
    r"(?:=|×|²|³|sqrt\b|sum\b|integral\b|median\b|MAD\b|"
    r"variance\b|scale\b|upper\b|excess\b|PF\b|SEC\b|z\b)"
)


def is_formula_text_block(language: str, lines: list[str]) -> bool:
    if language.lower() != "text":
        return False
    content = [line for line in lines if line.strip()]
    if not content:
        return False
    matches = sum(bool(FORMULA_TEXT_SIGNAL.search(line)) for line in content)
    return matches >= max(1, (len(content) + 1) // 2)


def formula_line_markup(line: str) -> str:
    pieces = re.split(r"(\s(?:=|×|\+|/|-)\s)", line)
    rendered: list[str] = []
    for piece in pieces:
        rendered.append(html.escape(piece))
        if re.fullmatch(r"\s(?:=|×|\+|/|-)\s", piece):
            rendered.append("<wbr>")
    return "".join(rendered)


def render_fenced_block(language: str, lines: list[str]) -> str:
    language_attr = html.escape(language, quote=True)
    if is_formula_text_block(language, lines):
        rendered = "\n".join(formula_line_markup(line) for line in lines)
        return (
            f'<pre class="formula-block" data-language="{language_attr}"><code>'
            f"{rendered}</code></pre>"
        )
    return (
        f'<pre data-language="{language_attr}"><code>'
        f'{html.escape(chr(10).join(lines))}</code></pre>'
    )


def inline_markup(value: str) -> str:
    protected: list[str] = []

    def protect(fragment: str) -> str:
        protected.append(fragment)
        return f"\x00{len(protected) - 1}\x00"

    def image_repl(match: re.Match[str]) -> str:
        alt, raw_path = match.group(1), match.group(2)
        path = resolve_image_path(raw_path)
        src = image_data_uri(path)
        return protect(
            f'<figure class="book-figure"><img src="{src}" alt="{html.escape(alt)}">'
            f'<figcaption>{html.escape(alt)}</figcaption></figure>'
        )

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
    list_start = 1

    def flush_paragraph() -> None:
        nonlocal paragraph
        if paragraph:
            text = " ".join(item.strip() for item in paragraph)
            output.append(f"<p>{inline_markup(text)}</p>")
            paragraph = []

    def flush_list() -> None:
        nonlocal list_type, list_items, list_start
        if list_items:
            tag = "ol" if list_type == "ol" else "ul"
            start_attr = f' start="{list_start}"' if tag == "ol" and list_start != 1 else ""
            items = "".join(f"<li>{inline_markup(item)}</li>" for item in list_items)
            output.append(f"<{tag}{start_attr}>{items}</{tag}>")
        list_type = None
        list_items = []
        list_start = 1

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
            output.append(render_fenced_block(language, code_lines))
            index += 1
            continue

        if re.fullmatch(r"!\[[^]]*\]\([^)]+\)", line.strip()):
            flush_paragraph()
            flush_list()
            output.append(inline_markup(line.strip()))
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
            if index >= len(lines):
                raise ValueError("unclosed display-math block")
            equation = mathml_from_latex(" ".join(math_lines))
            output.append(f'<div class="equation">{equation}</div>')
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
        numbered = re.match(r"^\s*(\d+)[.)]\s+(.+)$", line)
        if bullet or numbered:
            flush_paragraph()
            desired = "ol" if numbered else "ul"
            if list_type and list_type != desired:
                flush_list()
            if not list_items and numbered:
                list_start = int(numbered.group(1))
            list_type = desired
            list_items.append(numbered.group(2) if numbered else bullet.group(1))
            index += 1
            continue

        if re.fullmatch(r"\s*---+\s*", line):
            flush_paragraph()
            flush_list()
            lookahead = index + 1
            while lookahead < len(lines) and not lines[lookahead].strip():
                lookahead += 1
            next_heading = heading_by_line.get(lookahead)
            if not next_heading or next_heading["level"] > 2:
                output.append('<hr class="section-rule">')
            index += 1
            continue

        paragraph.append(line)
        index += 1

    flush_paragraph()
    flush_list()
    return "\n".join(output), headings


def toc_headings(headings: list[dict]) -> list[dict]:
    return [
        heading
        for heading in headings
        if heading["level"] <= 2 and heading["title"] != "들어가는 글"
    ]


def build_toc(
    headings: list[dict], page_numbers: dict[str, int] | None = None
) -> str:
    entries = toc_headings(headings)
    expected_ids = {heading["id"] for heading in entries}
    if page_numbers is not None:
        if set(page_numbers) != expected_ids:
            missing = sorted(expected_ids - set(page_numbers))
            extra = sorted(set(page_numbers) - expected_ids)
            raise ValueError(f"TOC page map differs from headings: missing={missing}, extra={extra}")
        invalid = {
            key: value
            for key, value in page_numbers.items()
            if not isinstance(value, int) or isinstance(value, bool) or not 1 <= value <= 999
        }
        if invalid:
            raise ValueError(f"TOC page numbers must be integers from 1 to 999: {invalid}")

    rows = []
    for heading in entries:
        title = heading["title"]
        css_class = "toc-part" if heading["level"] == 1 else "toc-chapter"
        page = "000" if page_numbers is None else str(page_numbers[heading["id"]])
        rows.append(
            f'<li class="{css_class}"><a href="#{heading["id"]}">'
            f'<span class="toc-title">{html.escape(title)}</span>'
            '<span class="toc-leader" aria-hidden="true"></span>'
            f'<span class="toc-page-number">{page}</span></a></li>'
        )
    return '<nav class="toc-page"><h1>목차</h1><ol>' + "".join(rows) + "</ol></nav>"


def html_template(body_html: str, toc_html: str, *, build_date: str) -> str:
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
    .cover .signal svg { display: block; width: 100%; height: 86mm; }
    .cover .meta { margin-top: auto; display: flex; justify-content: space-between; align-items: end; color: var(--muted); font-size: 9.5pt; border-top: 1px solid var(--border); padding-top: 5mm; }
    .edition-note { break-after: page; padding-top: 12mm; }
    .edition-note h2 { color: var(--teal); }
    .toc-page { page: toc; break-before: page; break-after: page; }
    .toc-page h1 { margin-top: 0; }
    .toc-page ol { list-style: none; margin: 0; padding: 0; column-count: 2; column-gap: 10mm; }
    .toc-page li { break-inside: avoid; margin: 0 0 2.5mm; }
    .toc-page a { color: var(--ink); text-decoration: none; display: grid; grid-template-columns: minmax(0, auto) minmax(4mm, 1fr) 3ch; gap: 1.2mm; align-items: baseline; }
    .toc-page a:hover { text-decoration: none; }
    .toc-title { min-width: 0; }
    .toc-leader { border-bottom: .5px dotted #9FB9B5; transform: translateY(-.8mm); }
    .toc-page-number { width: 3ch; text-align: right; font-variant-numeric: tabular-nums; white-space: nowrap; }
    .toc-part { font-weight: 700; color: var(--teal); margin-top: 4mm !important; }
    .toc-part a { color: var(--teal); }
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
    code { font-family: Menlo, Consolas, monospace; font-size: .9em; background: #EEF2F1; padding: .2em .35em; border-radius: 2px; word-break: normal; overflow-wrap: anywhere; }
    pre { font-family: Menlo, Consolas, monospace; font-size: 8.5pt; line-height: 1.5; background: #162826; color: #F3F6F5; padding: 4mm; border-left: 3px solid #4EA69E; white-space: pre-wrap; overflow-wrap: anywhere; break-inside: avoid; margin: 3mm 0 5mm; }
    pre code { color: inherit; background: none; padding: 0; }
    pre.formula-block { font-family: "STIX Two Math", "Cambria Math", "Times New Roman", Pretendard, serif; font-size: 9.4pt; line-height: 1.58; background: #F7F9F8; color: #18302E; border: 1px solid var(--border); border-left: 3px solid var(--amber); white-space: pre-wrap; overflow-wrap: normal; word-break: normal; font-variant-numeric: tabular-nums; }
    pre.formula-block code { font-family: inherit; font-size: inherit; white-space: inherit; overflow-wrap: inherit; word-break: inherit; }
    .equation { text-align: center; font-family: "STIX Two Math", "Cambria Math", "Times New Roman", Pretendard, serif; font-size: 10.2pt; background: var(--surface); border: 1px solid var(--border); padding: 3mm 4mm; margin: 3mm 5mm 5mm; break-inside: avoid; }
    .equation math { display: block; max-width: 100%; margin: 0 auto; font-family: inherit; }
    .equation mtext { font-family: Pretendard, "Apple SD Gothic Neo", sans-serif; }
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
    .book-figure { padding: 2mm; border: 1px solid var(--border); background: #fff; counter-increment: figure; }
    .book-figure figcaption::before { content: "그림 " counter(figure) ". "; }
    .missing-image { color: var(--red); font-weight: 700; }
    .references a { overflow-wrap: anywhere; }
    @media print {
      a { color: inherit; }
      h1, h2, h3, figure, table, pre, .equation, .callout { -webkit-print-color-adjust: exact; print-color-adjust: exact; }
    }
    """

    cover = f"""
    <section class="cover">
      <div class="cover-kicker">Korean Technical Study Edition · Version {VERSION}</div>
      <h1>RTU 전력 데이터 분석 A to Z</h1>
      <div class="subtitle">전기 기초부터 3,369만 행 EDA, 전력 품질 진단, 강건 이상 탐지, 현장 검증까지</div>
      <div class="signal" aria-label="원시 계측에서 현장 검증까지 이어지는 분석 흐름">
        <svg viewBox="0 0 900 330" role="img" aria-labelledby="cover-signal-title">
          <title id="cover-signal-title">데이터, 품질, 맥락, 조치의 분석 흐름</title>
          <defs>
            <linearGradient id="signal-fill" x1="0" y1="0" x2="1" y2="0">
              <stop offset="0" stop-color="#0F6B66" stop-opacity="0.14"/>
              <stop offset="1" stop-color="#C28219" stop-opacity="0.08"/>
            </linearGradient>
          </defs>
          <rect x="1" y="1" width="898" height="328" rx="12" fill="url(#signal-fill)" stroke="#D6DEDB"/>
          <path d="M80 235 C170 220, 205 110, 315 145 S480 265, 585 155 S720 85, 820 105" fill="none" stroke="#0F6B66" stroke-width="8" stroke-linecap="round"/>
          <path d="M80 255 H820" fill="none" stroke="#9FB9B5" stroke-width="2" stroke-dasharray="8 10"/>
          <g fill="#132B2A" font-family="Pretendard, sans-serif" font-size="25" font-weight="600" text-anchor="middle">
            <text x="115" y="295">DATA</text><text x="335" y="295">QUALITY</text>
            <text x="565" y="295">CONTEXT</text><text x="785" y="295">ACTION</text>
          </g>
          <g fill="#0F6B66">
            <circle cx="80" cy="235" r="11"/><circle cx="315" cy="145" r="11"/>
            <circle cx="585" cy="155" r="11"/><circle cx="820" cy="105" r="11"/>
          </g>
        </svg>
      </div>
      <div class="meta"><span>학습용 종합 전자책</span><span>{build_date}</span></div>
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


def sync_canonical_figures() -> dict[str, dict]:
    missing = [name for name in FIGURE_FILES if not (CANONICAL_FIGURE_DIR / name).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing canonical analysis figures: {missing}")
    FIGURE_DIR.mkdir(parents=True, exist_ok=True)
    records: dict[str, dict] = {}
    for name in FIGURE_FILES:
        source = CANONICAL_FIGURE_DIR / name
        destination = FIGURE_DIR / name
        source_sha = sha256_file(source)
        if not destination.is_file() or sha256_file(destination) != source_sha:
            staged = destination.with_name(f".{destination.name}.promote")
            shutil.copy2(source, staged)
            os.replace(staged, destination)
        records[name] = {
            "canonical": artifact_record(source, base=PROJECT_ROOT),
            "archive": artifact_record(destination, base=PROJECT_ROOT),
        }
        if records[name]["canonical"]["sha256"] != records[name]["archive"]["sha256"]:
            raise AssertionError(f"Figure synchronization failed: {name}")
    return records


def collect_inputs(figure_records: dict[str, dict]) -> dict:
    sources = {
        name: artifact_record(SOURCE_DIR / name, base=PROJECT_ROOT)
        for name in SOURCE_FILES
    }
    fonts = {
        name: artifact_record(ROOT / "fonts" / name, base=PROJECT_ROOT)
        for name in FONT_FILES
    }
    pipeline_paths = [
        Path(__file__).resolve(),
        QA_DIR / "audit_render.py",
        QA_DIR / "render_pdf_pages.swift",
    ]
    pipeline = {
        path.name: artifact_record(path, base=PROJECT_ROOT)
        for path in pipeline_paths
    }
    return {
        "sources": sources,
        "figures": figure_records,
        "fonts": fonts,
        "pipeline": pipeline,
    }


def build_manuscript(
    build_date: str, toc_page_numbers: dict[str, int] | None = None
) -> tuple[str, str, list[dict]]:
    missing = [name for name in SOURCE_FILES if not (SOURCE_DIR / name).is_file()]
    if missing:
        raise FileNotFoundError(f"Missing source files: {missing}")
    markdown_parts = [
        (SOURCE_DIR / name).read_text(encoding="utf-8").strip()
        for name in SOURCE_FILES
    ]
    master_markdown = "\n\n---\n\n".join(markdown_parts) + "\n"
    body_html, headings = parse_markdown(master_markdown)
    rendered_html = html_template(
        body_html,
        build_toc(headings, toc_page_numbers),
        build_date=build_date,
    )
    return master_markdown, rendered_html, headings


def resolve_chrome(explicit: str | None = None) -> Path:
    candidates: list[Path] = []
    for raw in (explicit, os.environ.get("CHROME_BIN")):
        if not raw:
            continue
        resolved = shutil.which(raw)
        candidates.append(Path(resolved) if resolved else Path(raw).expanduser())
    for command in ("google-chrome", "chromium", "chromium-browser", "microsoft-edge"):
        resolved = shutil.which(command)
        if resolved:
            candidates.append(Path(resolved))
    candidates.extend(CHROME_CANDIDATES)
    for candidate in candidates:
        if candidate.is_file() and os.access(candidate, os.X_OK):
            return candidate.resolve()
    raise FileNotFoundError(
        "No Chrome-compatible PDF renderer found. Set CHROME_BIN or pass --chrome-bin."
    )


def command_version(command: list[str]) -> str:
    result = subprocess.run(
        command,
        cwd=ROOT,
        check=True,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    return result.stdout.strip()


def run_command(command: list[str], *, env: dict[str, str] | None = None) -> str:
    result = subprocess.run(
        command,
        cwd=ROOT,
        check=False,
        text=True,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
        env=env,
    )
    if result.stdout:
        print(result.stdout.rstrip())
    if result.returncode:
        raise subprocess.CalledProcessError(
            result.returncode,
            command,
            output=result.stdout,
        )
    return result.stdout


def normalized_toc_text(value: str) -> str:
    return " ".join(value.split())


def validate_toc_map(
    payload: dict,
    *,
    pdf_path: Path,
    headings: list[dict],
    displayed_page_numbers: dict[str, int] | None = None,
    expected_destinations: dict[str, int] | None = None,
) -> dict[str, int]:
    """Bind PDFKit link evidence to the expected TOC order and visible pages."""

    if set(payload) != {"schema_version", "input_pdf", "page_count", "links"}:
        raise ValueError("TOC map has unexpected top-level fields")
    if payload.get("schema_version") != 1:
        raise ValueError("TOC map schema must be v1")
    input_pdf = payload.get("input_pdf")
    if not isinstance(input_pdf, dict) or set(input_pdf) != {"filename", "bytes", "sha256"}:
        raise ValueError("TOC map PDF identity is malformed")
    expected_identity = {
        "filename": pdf_path.name,
        "bytes": pdf_path.stat().st_size,
        "sha256": sha256_file(pdf_path),
    }
    if input_pdf != expected_identity:
        raise ValueError("TOC map is stale or belongs to a different PDF")

    page_count = payload.get("page_count")
    if not isinstance(page_count, int) or isinstance(page_count, bool) or page_count < 1:
        raise ValueError("TOC map page count must be positive")
    entries = toc_headings(headings)
    links = payload.get("links")
    if not isinstance(links, list) or len(links) != len(entries):
        actual_count = len(links) if isinstance(links, list) else None
        raise ValueError(f"TOC link count differs: expected={len(entries)}, actual={actual_count}")

    expected_ids = {heading["id"] for heading in entries}
    if displayed_page_numbers is not None and set(displayed_page_numbers) != expected_ids:
        raise ValueError("displayed TOC page map differs from headings")
    if expected_destinations is not None and set(expected_destinations) != expected_ids:
        raise ValueError("expected TOC destinations differ from headings")

    page_map: dict[str, int] = {}
    previous_key: tuple[int, int] | None = None
    next_order_by_page: dict[int, int] = {}
    required_link_fields = {
        "source_page",
        "source_order",
        "selected_title",
        "destination_page",
    }
    for heading, link in zip(entries, links):
        if not isinstance(link, dict) or set(link) != required_link_fields:
            raise ValueError("TOC link record is malformed")
        source_page = link.get("source_page")
        source_order = link.get("source_order")
        destination_page = link.get("destination_page")
        if any(
            not isinstance(value, int) or isinstance(value, bool)
            for value in (source_page, source_order, destination_page)
        ):
            raise ValueError("TOC link page/order fields must be integers")
        if not 1 <= source_page <= page_count or not 1 <= destination_page <= page_count:
            raise ValueError("TOC link page falls outside the PDF")
        expected_order = next_order_by_page.get(source_page, 1)
        if source_order != expected_order:
            raise ValueError("TOC source order is not contiguous within a page")
        next_order_by_page[source_page] = expected_order + 1
        key = (source_page, source_order)
        if previous_key is not None and key <= previous_key:
            raise ValueError("TOC links are not in source-page order")
        previous_key = key

        selected_title = link.get("selected_title")
        if not isinstance(selected_title, str) or not selected_title.strip():
            raise ValueError("TOC link has no selected title")
        title = normalized_toc_text(heading["title"])
        displayed_page = (
            "000"
            if displayed_page_numbers is None
            else str(displayed_page_numbers[heading["id"]])
        )
        selected = normalized_toc_text(selected_title)
        page_offsets = [
            match.start()
            for match in re.finditer(re.escape(displayed_page), selected)
        ]
        title_matches_after_page_removal = any(
            normalized_toc_text(
                selected[:offset] + selected[offset + len(displayed_page) :]
            )
            == title
            for offset in page_offsets
        )
        if not title_matches_after_page_removal:
            raise ValueError(
                f"TOC selected title/page differs for {heading['id']}: {selected!r}"
            )
        if expected_destinations is not None and (
            destination_page != expected_destinations[heading["id"]]
        ):
            raise ValueError(f"TOC destination shifted for {heading['id']}")
        page_map[heading["id"]] = destination_page

    return page_map


def extract_toc_map(pdf_path: Path, output_path: Path) -> dict:
    output_path.unlink(missing_ok=True)
    swift_env = os.environ.copy()
    swift_env.setdefault("CLANG_MODULE_CACHE_PATH", "/private/tmp/rtu_swift_clang_cache")
    swift_env.setdefault("SWIFT_MODULE_CACHE_PATH", "/private/tmp/rtu_swift_module_cache")
    run_command(
        [
            "swift",
            str(QA_DIR / "render_pdf_pages.swift"),
            "--toc-map",
            str(pdf_path),
            str(output_path),
        ],
        env=swift_env,
    )
    if not output_path.is_file():
        raise AssertionError("PDFKit did not create TOC link evidence")
    return json.loads(output_path.read_text(encoding="utf-8"))


def render_pdf(chrome: Path, html_path: Path, pdf_path: Path) -> list[str]:
    flags = [
        "--headless=new",
        "--disable-gpu",
        "--disable-extensions",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_path}",
    ]
    run_command([str(chrome), *flags, html_path.resolve().as_uri()])
    if not pdf_path.is_file() or pdf_path.stat().st_size == 0:
        raise AssertionError("Chrome did not create a non-empty PDF")
    return [*flags[:-1], "--print-to-pdf=<staged-path>"]


def render_and_audit(
    *,
    pdf_path: Path,
    html_path: Path,
    work_dir: Path,
    chrome_version: str,
    swift_version: str,
) -> tuple[dict, Path]:
    pages_dir = work_dir / "pages"
    audit_dir = work_dir / "audit"
    pages_dir.mkdir()
    audit_dir.mkdir()

    swift_env = os.environ.copy()
    swift_env.setdefault("CLANG_MODULE_CACHE_PATH", "/private/tmp/rtu_swift_clang_cache")
    swift_env.setdefault("SWIFT_MODULE_CACHE_PATH", "/private/tmp/rtu_swift_module_cache")
    run_command(
        [
            "swift",
            str(QA_DIR / "render_pdf_pages.swift"),
            str(pdf_path),
            str(pages_dir),
        ],
        env=swift_env,
    )
    audit_command = [
            sys.executable,
            str(QA_DIR / "audit_render.py"),
            str(pages_dir),
            str(audit_dir),
            "--pdf",
            str(pdf_path),
            "--html",
            str(html_path),
            "--pdf-label",
            f"editions/{BOOK_STEM}.pdf",
            "--html-label",
            f"sources/{BOOK_STEM}.html",
            "--pdf-renderer",
            chrome_version,
            "--page-renderer",
            f"PDFKit via {swift_version.splitlines()[0]}",
            "--expected-figures",
            str(len(FIGURE_FILES)),
        ]
    report_path = audit_dir / "render_audit.json"
    try:
        run_command(audit_command)
    except subprocess.CalledProcessError as error:
        if report_path.is_file():
            failed_report = TMP_PDF_DIR / "last_failed_render_audit.json"
            shutil.copy2(report_path, failed_report)
            report = json.loads(report_path.read_text(encoding="utf-8"))
            raise AssertionError(
                f"PDF QA did not pass: {report.get('failed_checks')}; "
                f"details retained at {failed_report}"
            ) from error
        raise
    report = json.loads(report_path.read_text(encoding="utf-8"))
    if report.get("status") != "PASS":
        raise AssertionError(f"PDF QA did not pass: {report.get('failures')}")
    return report, audit_dir


def promote_copy(source: Path, destination: Path) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    staged = destination.with_name(f".{destination.name}.promote")
    shutil.copy2(source, staged)
    os.replace(staged, destination)


def remove_path(path: Path) -> None:
    if path.is_dir():
        shutil.rmtree(path)
    else:
        path.unlink(missing_ok=True)


def snapshot_paths(paths: list[Path], backup_root: Path) -> list[tuple[Path, Path | None]]:
    """Snapshot the generated release set so a failed promotion can roll back."""

    backup_root.mkdir(parents=True, exist_ok=True)
    snapshots: list[tuple[Path, Path | None]] = []
    for index, path in enumerate(paths):
        if not path.exists():
            snapshots.append((path, None))
            continue
        backup = backup_root / f"{index:02d}-{path.name}"
        if path.is_dir():
            shutil.copytree(path, backup)
        else:
            shutil.copy2(path, backup)
        snapshots.append((path, backup))
    return snapshots


def restore_paths(snapshots: list[tuple[Path, Path | None]]) -> None:
    for path, backup in reversed(snapshots):
        remove_path(path)
        if backup is None:
            continue
        path.parent.mkdir(parents=True, exist_ok=True)
        if backup.is_dir():
            shutil.copytree(backup, path)
        else:
            promote_copy(backup, path)


def promote_directory(source: Path, destination: Path) -> None:
    """Populate a sibling directory completely before swapping it into place."""

    destination.parent.mkdir(parents=True, exist_ok=True)
    staged = destination.with_name(f".{destination.name}.promote")
    previous = destination.with_name(f".{destination.name}.previous")
    remove_path(staged)
    remove_path(previous)
    shutil.copytree(source, staged)
    if destination.exists():
        os.replace(destination, previous)
    try:
        os.replace(staged, destination)
    except Exception:
        if previous.exists() and not destination.exists():
            os.replace(previous, destination)
        raise
    remove_path(previous)


def build_manifest(
    *,
    build_date: str,
    headings: list[dict],
    master_markdown: str,
    inputs: dict,
    chrome_version: str,
    chrome_flags: list[str],
    swift_version: str,
    qa_report: dict,
) -> dict:
    markdown_path = SOURCE_DIR / f"{BOOK_STEM}.md"
    html_path = SOURCE_DIR / f"{BOOK_STEM}.html"
    pdf_path = EDITION_DIR / f"{BOOK_STEM}.pdf"
    qa_path = QA_DIR / "render_audit.json"
    contact_sheets = [
        artifact_record(path, base=PROJECT_ROOT)
        for path in canonical_contact_sheet_paths(CONTACT_SHEET_DIR)
    ]
    tools = {
        "python": platform.python_version(),
        "platform": platform.platform(),
        "chrome": chrome_version,
        "swift": swift_version,
        "pillow": qa_report.get("tools", {}).get("pillow"),
        "pdf_renderer_flags": chrome_flags,
    }
    settings = {
        "pipeline_version": PIPELINE_VERSION,
        "build_date": build_date,
        "expected_figures": len(FIGURE_FILES),
        "qa_schema_version": qa_report.get("qa_schema_version"),
        "pdf_renderer": chrome_version,
        "page_renderer": qa_report.get("tools", {}).get("page_renderer"),
    }
    input_fingerprint = canonical_fingerprint(
        {"inputs": inputs, "settings": settings, "tools": tools}
    )
    artifacts = {
        "markdown": artifact_record(markdown_path, base=PROJECT_ROOT),
        "html": artifact_record(html_path, base=PROJECT_ROOT),
        "pdf": artifact_record(pdf_path, base=PROJECT_ROOT),
        "qa_report": artifact_record(qa_path, base=PROJECT_ROOT),
        "render_metadata": artifact_record(RENDER_METADATA_PATH, base=PROJECT_ROOT),
        "contact_sheets": contact_sheets,
    }
    visual_review_path = QA_DIR / "visual_review.json"
    visual_review: dict = {"status": "NOT_REVIEWED"}
    if visual_review_path.is_file():
        candidate = json.loads(visual_review_path.read_text(encoding="utf-8"))
        expected_sheets = {
            record["path"]: record["sha256"] for record in contact_sheets
        }
        if (
            candidate.get("visual_review_schema_version") == 1
            and candidate.get("status") == "PASS"
            and isinstance(candidate.get("reviewer"), str)
            and bool(candidate["reviewer"].strip())
            and isinstance(candidate.get("reviewed_at"), str)
            and bool(candidate["reviewed_at"].strip())
            and isinstance(candidate.get("notes"), str)
            and bool(candidate["notes"].strip())
            and candidate.get("pdf_sha256") == artifacts["pdf"]["sha256"]
            and candidate.get("rendered_pages_sha256")
            == qa_report["rendered_pages_sha256"]
            and candidate.get("contact_sheet_sha256") == expected_sheets
        ):
            artifacts["visual_review"] = artifact_record(
                visual_review_path, base=PROJECT_ROOT
            )
            visual_review = {
                "status": "PASS",
                "reviewer": candidate.get("reviewer"),
                "reviewed_at": candidate.get("reviewed_at"),
                "evidence": artifacts["visual_review"],
            }
        else:
            visual_review = {"status": "STALE"}
    return {
        "manifest_schema_version": MANIFEST_SCHEMA_VERSION,
        "title": "RTU 전력 데이터 분석 A to Z",
        "version": VERSION,
        "language": "ko",
        "build_date": build_date,
        "source_files": SOURCE_FILES,
        "source_markdown": markdown_path.name,
        "source_html": html_path.name,
        "figures": FIGURE_FILES,
        "chapters": sum(
            1 for item in headings if re.match(r"^(?:제)?\d+장\.", item["title"])
        ),
        "exercises": sum(
            1 for item in headings if re.match(r"^실습\s+\d+\.", item["title"])
        ),
        "character_count": len(master_markdown),
        "pdf": str(pdf_path.relative_to(ROOT)),
        "pdf_bytes": pdf_path.stat().st_size,
        "pdf_sha256": sha256_file(pdf_path),
        "pdf_pages": qa_report["pages"],
        "input_fingerprint": input_fingerprint,
        "inputs": inputs,
        "tools": tools,
        "build_settings": settings,
        "artifacts": artifacts,
        "relations": {
            "pdf_input_html_sha256": artifacts["html"]["sha256"],
            "qa_input_pdf_sha256": qa_report["pdf"]["sha256"],
            "qa_input_html_sha256": qa_report["html"]["sha256"],
            "rendered_pages_sha256": qa_report["rendered_pages_sha256"],
        },
        "qa": {
            "status": qa_report["status"],
            "report": artifacts["qa_report"],
            "contact_sheets": contact_sheets,
            "nearly_blank_pages": qa_report["nearly_blank_pages"],
            "edge_touch_pages": qa_report["edge_touch_pages"],
            "overflow_risk_pages": qa_report.get("overflow_risk_pages", []),
            "glyph_issue_pages": qa_report.get("glyph_issue_pages", []),
            "link_failures": qa_report.get("link_failures", []),
            "link_failure_count": qa_report.get("link_failure_count", 0),
            "visual_review": visual_review,
            "min_ink_ratio": qa_report["min_ink_ratio"],
            "max_ink_ratio": qa_report["max_ink_ratio"],
        },
    }


def iter_manifest_records(manifest: dict):
    for group in ("sources", "fonts", "pipeline"):
        yield from manifest["inputs"][group].values()
    for pair in manifest["inputs"]["figures"].values():
        yield pair["canonical"]
        yield pair["archive"]
    artifacts = manifest["artifacts"]
    for name in ("markdown", "html", "pdf", "qa_report", "render_metadata"):
        yield artifacts[name]
    yield from artifacts["contact_sheets"]
    if "visual_review" in artifacts:
        yield artifacts["visual_review"]


def verify_manifest() -> dict:
    manifest_path = ROOT / "manifest.json"
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
    if manifest.get("manifest_schema_version") != MANIFEST_SCHEMA_VERSION:
        raise AssertionError("manifest schema is not current")
    for record in iter_manifest_records(manifest):
        path = PROJECT_ROOT / record["path"]
        if not path.is_file():
            raise FileNotFoundError(record["path"])
        actual = artifact_record(path, base=PROJECT_ROOT)
        if actual != record:
            raise AssertionError(f"manifest record differs: {record['path']}")
    expected_fingerprint = canonical_fingerprint(
        {
            "inputs": manifest["inputs"],
            "settings": manifest["build_settings"],
            "tools": manifest["tools"],
        }
    )
    if expected_fingerprint != manifest["input_fingerprint"]:
        raise AssertionError("input fingerprint differs")
    qa_report = json.loads((QA_DIR / "render_audit.json").read_text(encoding="utf-8"))
    if qa_report.get("status") != "PASS":
        raise AssertionError("QA status is not PASS")
    artifacts = manifest["artifacts"]
    relations = manifest.get("relations", {})
    if qa_report["pdf"]["sha256"] != artifacts["pdf"]["sha256"]:
        raise AssertionError("QA is not bound to the current PDF")
    if qa_report["html"]["sha256"] != artifacts["html"]["sha256"]:
        raise AssertionError("QA is not bound to the current HTML")
    if (
        qa_report.get("render_metadata", {}).get("artifact", {}).get("sha256")
        != artifacts["render_metadata"]["sha256"]
    ):
        raise AssertionError("QA is not bound to the promoted render metadata")
    if manifest.get("pdf_sha256") != artifacts["pdf"]["sha256"]:
        raise AssertionError("top-level PDF SHA differs from the PDF artifact")
    if manifest.get("pdf_bytes") != artifacts["pdf"]["bytes"]:
        raise AssertionError("top-level PDF bytes differ from the PDF artifact")
    if manifest.get("pdf_pages") != qa_report.get("pages"):
        raise AssertionError("manifest page count differs from QA")
    expected_relations = {
        "pdf_input_html_sha256": artifacts["html"]["sha256"],
        "qa_input_pdf_sha256": qa_report["pdf"]["sha256"],
        "qa_input_html_sha256": qa_report["html"]["sha256"],
        "rendered_pages_sha256": qa_report["rendered_pages_sha256"],
    }
    if relations != expected_relations:
        raise AssertionError("manifest artifact relations differ from current QA evidence")
    failure_pages = (
        qa_report.get("nearly_blank_pages", [])
        + qa_report.get("edge_touch_pages", [])
        + qa_report.get("overflow_risk_pages", [])
        + qa_report.get("glyph_issue_pages", [])
    )
    if qa_report.get("failed_checks") or failure_pages or qa_report.get("link_failure_count"):
        raise AssertionError("QA report contains failed checks, pages, or links")
    qa_sheets = {
        item["filename"]: (item["bytes"], item["sha256"])
        for item in qa_report.get("contact_sheets", [])
    }
    manifest_sheets = {
        Path(item["path"]).name: (item["bytes"], item["sha256"])
        for item in artifacts.get("contact_sheets", [])
    }
    if not qa_sheets or qa_sheets != manifest_sheets:
        raise AssertionError("contact-sheet manifest differs from QA evidence")
    visual_review = manifest.get("qa", {}).get("visual_review", {})
    if visual_review.get("status") == "PASS":
        review = json.loads((QA_DIR / "visual_review.json").read_text(encoding="utf-8"))
        if review.get("pdf_sha256") != artifacts["pdf"]["sha256"]:
            raise AssertionError("visual review is not bound to the current PDF")
        if review.get("rendered_pages_sha256") != qa_report["rendered_pages_sha256"]:
            raise AssertionError("visual review is not bound to the current raster fingerprint")
        expected_sheet_map = {
            item["path"]: item["sha256"] for item in artifacts["contact_sheets"]
        }
        if review.get("contact_sheet_sha256") != expected_sheet_map:
            raise AssertionError("visual review is not bound to the current contact sheets")
    print(
        f"verify: PASS | pages={manifest['pdf_pages']} | "
        f"fingerprint={manifest['input_fingerprint']}"
    )
    return manifest


def approve_visual_review(*, reviewer: str, notes: str) -> dict:
    manifest = verify_manifest()
    qa_report = json.loads((QA_DIR / "render_audit.json").read_text(encoding="utf-8"))
    if qa_report.get("status") != "PASS":
        raise AssertionError("automated QA must pass before visual approval")
    sheets = manifest["artifacts"]["contact_sheets"]
    review = {
        "visual_review_schema_version": 1,
        "status": "PASS",
        "reviewer": reviewer,
        "reviewed_at": datetime.now(timezone.utc).isoformat(),
        "notes": notes,
        "pdf_sha256": manifest["artifacts"]["pdf"]["sha256"],
        "rendered_pages_sha256": qa_report["rendered_pages_sha256"],
        "contact_sheet_sha256": {
            record["path"]: record["sha256"] for record in sheets
        },
    }
    review_path = QA_DIR / "visual_review.json"
    manifest_path = ROOT / "manifest.json"
    staged_review = QA_DIR / ".visual_review.json.promote"
    staged_manifest = ROOT / ".manifest.json.visual-review"
    with tempfile.TemporaryDirectory(prefix="rtu-ebook-review-", dir=TMP_PDF_DIR) as temp_name:
        snapshots = snapshot_paths(
            [review_path, manifest_path], Path(temp_name) / "release-backup"
        )
        try:
            staged_review.write_text(
                json.dumps(review, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(staged_review, review_path)
            record = artifact_record(review_path, base=PROJECT_ROOT)
            manifest["artifacts"]["visual_review"] = record
            manifest["qa"]["visual_review"] = {
                "status": "PASS",
                "reviewer": reviewer,
                "reviewed_at": review["reviewed_at"],
                "evidence": record,
            }
            staged_manifest.write_text(
                json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            os.replace(staged_manifest, manifest_path)
            verify_manifest()
        except Exception:
            restore_paths(snapshots)
            raise
        finally:
            staged_review.unlink(missing_ok=True)
            staged_manifest.unlink(missing_ok=True)
    print("visual review: PASS")
    return review


def parse_args(argv: list[str] | None = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description="Build, render, audit, and bind the complete RTU ebook release."
    )
    actions = parser.add_mutually_exclusive_group()
    actions.add_argument("--verify", action="store_true", help="verify current manifest bindings without rebuilding")
    actions.add_argument(
        "--approve-visual-review",
        action="store_true",
        help="bind a completed human contact-sheet review to the current PDF/raster fingerprint",
    )
    parser.add_argument("--chrome-bin", help="Chrome/Chromium executable (or set CHROME_BIN)")
    parser.add_argument("--build-date", default=date.today().isoformat(), help="cover/manifest date in YYYY-MM-DD")
    parser.add_argument("--reviewer", help="reviewer name for --approve-visual-review")
    parser.add_argument("--review-notes", default="All generated contact sheets inspected.")
    return parser.parse_args(argv)


def build_release(args: argparse.Namespace) -> None:
    date.fromisoformat(args.build_date)

    chrome = resolve_chrome(args.chrome_bin)
    chrome_version = command_version([str(chrome), "--version"])
    swift_version = command_version(["swift", "--version"])
    master_markdown, rendered_html, headings = build_manuscript(args.build_date)

    TMP_PDF_DIR.mkdir(parents=True, exist_ok=True)
    markdown_path = SOURCE_DIR / f"{BOOK_STEM}.md"
    html_path = SOURCE_DIR / f"{BOOK_STEM}.html"
    pdf_path = EDITION_DIR / f"{BOOK_STEM}.pdf"
    qa_path = QA_DIR / "render_audit.json"
    manifest_path = ROOT / "manifest.json"
    staged_manifest = ROOT / ".manifest.json.build"
    staged_markdown = SOURCE_DIR / f".{BOOK_STEM}.build.md"
    staged_html = SOURCE_DIR / f".{BOOK_STEM}.build.html"
    staged_markdown.write_text(master_markdown, encoding="utf-8")
    staged_html.write_text(rendered_html, encoding="utf-8")

    try:
        with tempfile.TemporaryDirectory(prefix="rtu-ebook-", dir=TMP_PDF_DIR) as temp_name:
            work_dir = Path(temp_name)
            discovery_pdf = work_dir / "toc-discovery.pdf"
            discovery_map_path = work_dir / "toc-discovery.json"
            staged_pdf = work_dir / f"{BOOK_STEM}.pdf"
            final_map_path = work_dir / "toc-final.json"

            render_pdf(chrome, staged_html, discovery_pdf)
            discovery_map = extract_toc_map(discovery_pdf, discovery_map_path)
            toc_page_numbers = validate_toc_map(
                discovery_map,
                pdf_path=discovery_pdf,
                headings=headings,
            )

            final_markdown, rendered_html, final_headings = build_manuscript(
                args.build_date,
                toc_page_numbers,
            )
            if final_markdown != master_markdown or final_headings != headings:
                raise AssertionError("TOC pagination pass changed the manuscript structure")
            staged_html.write_text(rendered_html, encoding="utf-8")
            chrome_flags = render_pdf(chrome, staged_html, staged_pdf)
            final_map = extract_toc_map(staged_pdf, final_map_path)
            validated_final_pages = validate_toc_map(
                final_map,
                pdf_path=staged_pdf,
                headings=headings,
                displayed_page_numbers=toc_page_numbers,
                expected_destinations=toc_page_numbers,
            )
            if validated_final_pages != toc_page_numbers:
                raise AssertionError("TOC destination map changed after page-number insertion")

            qa_report, audit_dir = render_and_audit(
                pdf_path=staged_pdf,
                html_path=staged_html,
                work_dir=work_dir,
                chrome_version=chrome_version,
                swift_version=swift_version,
            )
            staged_contacts = work_dir / "contact-sheets-release"
            staged_contacts.mkdir()
            for sheet in canonical_contact_sheet_paths(audit_dir):
                shutil.copy2(sheet, staged_contacts / sheet.name)
            if not canonical_contact_sheet_paths(staged_contacts):
                raise AssertionError("QA did not produce contact sheets")
            # Finder/iCloud conflict copies are unmanaged user files. Preserve
            # them across the canonical directory swap but never bind them as
            # release evidence.
            if CONTACT_SHEET_DIR.is_dir():
                for existing in CONTACT_SHEET_DIR.iterdir():
                    if existing.is_file() and not CONTACT_SHEET_PATTERN.fullmatch(existing.name):
                        shutil.copy2(existing, staged_contacts / existing.name)
            release_paths = [
                FIGURE_DIR,
                markdown_path,
                html_path,
                pdf_path,
                qa_path,
                RENDER_METADATA_PATH,
                CONTACT_SHEET_DIR,
                manifest_path,
            ]
            snapshots = snapshot_paths(release_paths, work_dir / "release-backup")
            try:
                figure_records = sync_canonical_figures()
                inputs = collect_inputs(figure_records)
                os.replace(staged_markdown, markdown_path)
                os.replace(staged_html, html_path)
                promote_copy(staged_pdf, pdf_path)
                promote_copy(audit_dir / "render_audit.json", qa_path)
                promote_copy(work_dir / "pages" / "render_metadata.json", RENDER_METADATA_PATH)
                promote_directory(staged_contacts, CONTACT_SHEET_DIR)

                manifest = build_manifest(
                    build_date=args.build_date,
                    headings=headings,
                    master_markdown=master_markdown,
                    inputs=inputs,
                    chrome_version=chrome_version,
                    chrome_flags=chrome_flags,
                    swift_version=swift_version,
                    qa_report=qa_report,
                )
                staged_manifest.write_text(
                    json.dumps(manifest, ensure_ascii=False, indent=2) + "\n",
                    encoding="utf-8",
                )
                os.replace(staged_manifest, manifest_path)
                verify_manifest()
            except Exception:
                restore_paths(snapshots)
                raise

            print(json.dumps({
                "status": "PASS",
                "pages": manifest["pdf_pages"],
                "pdf_sha256": manifest["pdf_sha256"],
                "rendered_pages_sha256": manifest["relations"]["rendered_pages_sha256"],
                "input_fingerprint": manifest["input_fingerprint"],
            }, ensure_ascii=False, indent=2))
    finally:
        staged_markdown.unlink(missing_ok=True)
        staged_html.unlink(missing_ok=True)
        staged_manifest.unlink(missing_ok=True)


def main(argv: list[str] | None = None) -> None:
    args = parse_args(argv)
    with build_lock():
        if args.verify:
            verify_manifest()
            return
        if args.approve_visual_review:
            if not args.reviewer:
                raise SystemExit("--reviewer is required with --approve-visual-review")
            approve_visual_review(reviewer=args.reviewer, notes=args.review_notes)
            return
        build_release(args)


if __name__ == "__main__":
    main()
