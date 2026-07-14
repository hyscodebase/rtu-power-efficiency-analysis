from __future__ import annotations

import copy
import hashlib
import importlib.util
import re
import tempfile
import unittest
from pathlib import Path

from PIL import Image, ImageDraw


ROOT = Path(__file__).resolve().parents[1]
BUILD_PATH = (
    ROOT
    / "ebook_archive"
    / "RTU_Energy_Analytics_A_to_Z"
    / "sources"
    / "build_ebook.py"
)
QA_PATH = (
    ROOT
    / "ebook_archive"
    / "RTU_Energy_Analytics_A_to_Z"
    / "qa"
    / "audit_render.py"
)


def load_build_module():
    spec = importlib.util.spec_from_file_location("rtu_ebook_build", BUILD_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {BUILD_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def load_qa_module():
    spec = importlib.util.spec_from_file_location("rtu_ebook_qa", QA_PATH)
    if spec is None or spec.loader is None:
        raise RuntimeError(f"cannot import {QA_PATH}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


class EbookPipelineTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.build = load_build_module()
        cls.qa = load_qa_module()

    def test_manuscript_has_one_body_placement_per_figure_and_clickable_references(self) -> None:
        _, rendered_html, headings = self.build.build_manuscript("2026-07-14")

        self.assertEqual(rendered_html.count('class="book-figure"'), 7)
        self.assertEqual(rendered_html.count('<a href="http'), 12)
        self.assertNotIn("FIGURE_AFTER_CHAPTER", BUILD_PATH.read_text(encoding="utf-8"))
        self.assertTrue(headings)
        self.assertTrue(all(re.fullmatch(r"section-\d{3}", item["id"]) for item in headings))

    def test_numbered_lists_preserve_explicit_start_after_blank_lines(self) -> None:
        rendered, _ = self.build.parse_markdown(
            "1. first\n\n2. second\n\n12. twelfth\n"
        )

        self.assertIn("<ol><li>first</li></ol>", rendered)
        self.assertIn('<ol start="2"><li>second</li></ol>', rendered)
        self.assertIn('<ol start="12"><li>twelfth</li></ol>', rendered)

    def test_rule_before_major_heading_does_not_create_an_orphan_page_element(self) -> None:
        rendered, _ = self.build.parse_markdown(
            "앞 절의 끝\n\n---\n\n## 2장. 다음 장\n\n본문\n"
        )

        self.assertNotIn('class="section-rule"', rendered)
        self.assertIn('class="chapter-heading"', rendered)

    def test_input_fingerprint_is_order_independent_and_change_sensitive(self) -> None:
        left = {"sources": {"b": 2, "a": 1}, "settings": {"date": "2026-07-14"}}
        reordered = {"settings": {"date": "2026-07-14"}, "sources": {"a": 1, "b": 2}}
        changed = {"sources": {"b": 3, "a": 1}, "settings": {"date": "2026-07-14"}}

        self.assertEqual(
            self.build.canonical_fingerprint(left),
            self.build.canonical_fingerprint(reordered),
        )
        self.assertNotEqual(
            self.build.canonical_fingerprint(left),
            self.build.canonical_fingerprint(changed),
        )

    def test_case_study_text_uses_native_units_and_explicit_time_contract(self) -> None:
        master_markdown, _, _ = self.build.build_manuscript("2026-07-14")

        self.assertIn("unconfirmed/native", master_markdown)
        self.assertIn("22,042,800", master_markdown)
        self.assertIn("11,653,213", master_markdown)
        self.assertIn("9,360", master_markdown)
        self.assertIn("33,696,000", master_markdown)
        self.assertIn("10,837,487.172234", master_markdown)
        self.assertIn("N-1개 5초 인접 구간", master_markdown)
        self.assertIn("중복을 조용히 제거하지 않는다", master_markdown)
        self.assertNotIn("분석에서는 이를 W로 해석", master_markdown)
        self.assertNotIn("10,837.489 kWh", master_markdown)
        self.assertNotIn("10,837,493.258915", master_markdown)
        self.assertNotIn("0.0000469%", master_markdown)
        self.assertNotIn("41.3508 Wh", master_markdown)

        explanation = (
            ROOT / "RTU_Power_Efficiency_Analysis_Explanation_Script.md"
        ).read_text(encoding="utf-8")
        self.assertIn("33,696,000개", explanation)
        self.assertIn("0.00003%", explanation)
        self.assertNotIn("0.00005%", explanation)

    def test_raster_metrics_detect_blank_and_physical_edge_content(self) -> None:
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            blank_path = root / "page-001.png"
            edge_path = root / "page-002.png"
            Image.new("RGB", (100, 140), "white").save(blank_path)
            edged = Image.new("RGB", (100, 140), "white")
            ImageDraw.Draw(edged).line((0, 10, 0, 130), fill="black", width=2)
            edged.save(edge_path)

            blank = self.qa.page_metrics(blank_path)
            edge = self.qa.page_metrics(edge_path)

        self.assertEqual(blank["ink_ratio"], 0)
        self.assertIsNone(blank["content_bbox"])
        self.assertGreater(edge["edge_ink_pixels"], 0)
        self.assertTrue(edge["overflow_risk"])

    def test_html_audit_checks_anchors_links_figures_and_raw_latex(self) -> None:
        clean = self.qa.inspect_html(
            '<h1 id="section-001">제목</h1>'
            '<a href="#section-001">목차</a>'
            '<a href="https://example.com/reference">참고</a>'
            '<figure><img src="data:image/png;base64,AA=="></figure>',
            BUILD_PATH.parent,
            expected_figures=1,
        )
        broken = self.qa.inspect_html(
            '<a href="#missing">broken</a><p>https://example.com/raw \\frac{1}{2}</p>',
            BUILD_PATH.parent,
            expected_figures=0,
        )

        self.assertEqual(clean["external_link_count"], 1)
        self.assertFalse(clean["unresolved_anchors"])
        self.assertTrue(clean["figure_count_matches_expected"])
        self.assertEqual(broken["unresolved_anchors"], ["#missing"])
        self.assertEqual(broken["bare_unlinked_urls"], ["https://example.com/raw"])
        self.assertIn(r"\frac", broken["raw_latex_outside_code_style"][0])

    def test_display_math_emits_semantic_mathml(self) -> None:
        rendered, _ = self.build.parse_markdown(
            r"""\[
E_{Wh}=\sum_{i=1}^{N-1}P_i\times\frac{5}{3600}
\]
"""
        )

        self.assertIn('<math xmlns="http://www.w3.org/1998/Math/MathML"', rendered)
        self.assertIn('display="block"', rendered)
        self.assertIn("<mfrac>", rendered)
        self.assertIn("<msub>", rendered)
        self.assertIn("<msubsup>", rendered)
        self.assertNotIn(r"\frac", rendered)
        self.assertNotIn(r"\sum", rendered)

    def test_display_math_handles_text_spacing_and_fails_closed(self) -> None:
        rendered = self.build.mathml_from_latex(
            r"3010.26\;\text{native unit}\times0.25h"
        )

        self.assertIn('<mspace width="0.35em"/>', rendered)
        self.assertIn("<mtext>native unit</mtext>", rendered)
        self.assertNotIn(r"\;", rendered)
        with self.assertRaises(ValueError):
            self.build.mathml_from_latex(r"x=\unknown{1}")
        with self.assertRaises(ValueError):
            self.build.mathml_from_latex(r"\frac{1}")
        with self.assertRaises(ValueError):
            self.build.parse_markdown("\\[\nx=1\n")

    def test_html_audit_detects_spacing_commands_outside_code_only(self) -> None:
        audited = self.qa.inspect_html(
            r"<p>a\;b c\,d e\quad f g\qquad h</p>"
            r"<pre><code>a\;b c\,d e\quad f g\qquad h</code></pre>",
            BUILD_PATH.parent,
            expected_figures=0,
        )

        self.assertEqual(
            audited["raw_latex_outside_code_style"],
            [r"\,", r"\;", r"\qquad", r"\quad"],
        )

    def test_formula_like_text_fence_gets_formula_style_and_soft_breaks(self) -> None:
        rendered, _ = self.build.parse_markdown(
            "```text\nP = sqrt(3) × V_LL × I_L\nE = sum(P_i × 5 / 3600)\n```\n"
        )

        self.assertIn('<pre class="formula-block" data-language="text">', rendered)
        self.assertIn("<wbr>", rendered)
        self.assertIn("\nE ", rendered)

        ordinary, _ = self.build.parse_markdown(
            "```text\nmodule,timestamp,activePower\n```\n"
            "```python\nx = sqrt(3)\n```\n"
        )
        self.assertNotIn('class="formula-block"', ordinary)
        self.assertIn('<pre data-language="python"><code>', ordinary)

    def test_toc_renders_fixed_placeholders_and_numbered_whole_row_links(self) -> None:
        headings = [
            {"level": 1, "title": "들어가는 글", "id": "section-001"},
            {"level": 1, "title": "첫 부", "id": "section-002"},
            {"level": 2, "title": "첫 항목", "id": "section-003"},
            {"level": 3, "title": "제외 항목", "id": "section-004"},
        ]

        placeholder = self.build.build_toc(headings)
        numbered = self.build.build_toc(
            headings,
            {"section-002": 5, "section-003": 8},
        )

        self.assertEqual(placeholder.count('class="toc-page-number"'), 2)
        self.assertEqual(placeholder.count('class="toc-page-number">000'), 2)
        self.assertIn(
            '<a href="#section-002"><span class="toc-title">첫 부</span>',
            numbered,
        )
        self.assertIn('<span class="toc-page-number">5</span></a>', numbered)
        self.assertNotIn("들어가는 글", numbered)
        self.assertNotIn("제외 항목", numbered)
        with self.assertRaises(ValueError):
            self.build.build_toc(headings, {"section-002": 5})

    def test_toc_map_validation_binds_pdf_order_titles_and_destinations(self) -> None:
        headings = [
            {"level": 1, "title": "들어가는 글", "id": "section-001"},
            {"level": 1, "title": "첫 부", "id": "section-002"},
            {"level": 2, "title": "둘째 항목", "id": "section-003"},
            {"level": 3, "title": "제외", "id": "section-004"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            pdf_path = Path(directory) / "sample.pdf"
            pdf_path.write_bytes(b"synthetic PDF identity")
            payload = {
                "schema_version": 1,
                "input_pdf": {
                    "filename": pdf_path.name,
                    "bytes": pdf_path.stat().st_size,
                    "sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
                },
                "page_count": 9,
                "links": [
                    {
                        "source_page": 3,
                        "source_order": 1,
                        "selected_title": "첫 부 000",
                        "destination_page": 5,
                    },
                    {
                        "source_page": 3,
                        "source_order": 2,
                        "selected_title": "둘째 000 항목",
                        "destination_page": 8,
                    },
                ],
            }

            discovered = self.build.validate_toc_map(
                payload,
                pdf_path=pdf_path,
                headings=headings,
            )
            self.assertEqual(discovered, {"section-002": 5, "section-003": 8})

            final_payload = copy.deepcopy(payload)
            final_payload["links"][0]["selected_title"] = "첫 부 5"
            final_payload["links"][1]["selected_title"] = "둘째 8 항목"
            final = self.build.validate_toc_map(
                final_payload,
                pdf_path=pdf_path,
                headings=headings,
                displayed_page_numbers=discovered,
                expected_destinations=discovered,
            )
            self.assertEqual(final, discovered)

    def test_toc_map_validation_rejects_stale_or_unstable_evidence(self) -> None:
        headings = [
            {"level": 1, "title": "첫 부", "id": "section-001"},
            {"level": 2, "title": "둘째 항목", "id": "section-002"},
        ]
        with tempfile.TemporaryDirectory() as directory:
            pdf_path = Path(directory) / "sample.pdf"
            pdf_path.write_bytes(b"synthetic PDF identity")
            base = {
                "schema_version": 1,
                "input_pdf": {
                    "filename": pdf_path.name,
                    "bytes": pdf_path.stat().st_size,
                    "sha256": hashlib.sha256(pdf_path.read_bytes()).hexdigest(),
                },
                "page_count": 9,
                "links": [
                    {"source_page": 3, "source_order": 1, "selected_title": "첫 부 000", "destination_page": 5},
                    {"source_page": 3, "source_order": 2, "selected_title": "둘째 항목 000", "destination_page": 8},
                ],
            }
            mutations = {
                "schema": lambda value: value.update(schema_version=2),
                "stale_sha": lambda value: value["input_pdf"].update(sha256="0" * 64),
                "missing_link": lambda value: value["links"].pop(),
                "bad_order": lambda value: value["links"][1].update(source_order=3),
                "wrong_title": lambda value: value["links"][0].update(selected_title="다른 제목 000"),
                "out_of_range": lambda value: value["links"][0].update(destination_page=10),
            }
            for name, mutate in mutations.items():
                with self.subTest(name=name):
                    candidate = copy.deepcopy(base)
                    mutate(candidate)
                    with self.assertRaises(ValueError):
                        self.build.validate_toc_map(
                            candidate,
                            pdf_path=pdf_path,
                            headings=headings,
                        )

            shifted = copy.deepcopy(base)
            shifted["links"][0].update(selected_title="첫 부 5", destination_page=6)
            shifted["links"][1]["selected_title"] = "둘째 항목 8"
            with self.assertRaises(ValueError):
                self.build.validate_toc_map(
                    shifted,
                    pdf_path=pdf_path,
                    headings=headings,
                    displayed_page_numbers={"section-001": 5, "section-002": 8},
                    expected_destinations={"section-001": 5, "section-002": 8},
                )


if __name__ == "__main__":
    unittest.main()
