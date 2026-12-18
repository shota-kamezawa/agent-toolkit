"""Tests for skills/html-slides/ (SKILL.md, template.html, export_pdf.py)."""

import importlib.util
import io
import json
import os
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest
from unittest import mock
import zlib

REPO_ROOT = Path(__file__).resolve().parent.parent
PKG_DIR = REPO_ROOT / "skills" / "html-slides"
SKILL_DIR = PKG_DIR / "skills" / "html-slides"
SKILL_MD_PATH = SKILL_DIR / "SKILL.md"
TEMPLATE_PATH = SKILL_DIR / "assets" / "template.html"
SCRIPT_PATH = SKILL_DIR / "scripts" / "export_pdf.py"


def _load_export_module():
    spec = importlib.util.spec_from_file_location("export_pdf", SCRIPT_PATH)
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    sys.modules["export_pdf"] = module
    spec.loader.exec_module(module)
    return module


export_mod = _load_export_module()


def _make_synthetic_pdf(
    page_count: int,
    width_pt: float = 960.0,
    height_pt: float = 540.0,
    compress_objstm: bool = False,
) -> bytes:
    """Build a minimal PDF byte stream with configurable pages and MediaBox."""
    parts = [b"%PDF-1.5\n"]
    if compress_objstm:
        inner = []
        for idx in range(page_count):
            inner.append(
                f"<</Type /Page /Parent 2 0 R /MediaBox [0 0 {width_pt:.2f} {height_pt:.2f}]>>".encode(
                    "ascii"
                )
            )
        payload = b"\n".join(inner)
        compressed = zlib.compress(payload)
        parts.append(
            b"1 0 obj\n"
            + f"<</Type /ObjStm /N {page_count} /First 0 /Filter /FlateDecode /Length {len(compressed)}>>\n".encode(
                "ascii"
            )
            + b"stream\n"
            + compressed
            + b"\nendstream\nendobj\n"
        )
    else:
        parts.append(
            f"2 0 obj\n<</Type /Pages /Count {page_count}>>\nendobj\n".encode(
                "ascii"
            )
        )
        for idx in range(page_count):
            obj_num = idx + 3
            parts.append(
                (
                    f"{obj_num} 0 obj\n"
                    f"<</Type /Page /Parent 2 0 R /MediaBox [0 0 {width_pt:.2f} {height_pt:.2f}]>>\n"
                    "endobj\n"
                ).encode("ascii")
            )
    parts.append(b"%%EOF\n")
    return b"".join(parts)


class TestSkillMetadataAndAssets(unittest.TestCase):
    def test_required_package_files_exist(self) -> None:
        for path in (
            PKG_DIR / ".antigravity-plugin" / "plugin.json",
            PKG_DIR / "README.md",
            SKILL_MD_PATH,
            TEMPLATE_PATH,
            SCRIPT_PATH,
        ):
            self.assertTrue(path.is_file(), f"Missing required file: {path}")
        self.assertFalse(
            (PKG_DIR / "plugin.json").exists(),
            "Package must place plugin.json under .antigravity-plugin/ to avoid APM Claude parking",
        )
        self.assertFalse((PKG_DIR / "apm.yml").exists())

        pkg_readme = (PKG_DIR / "README.md").read_text(encoding="utf-8")
        for token in (
            "agy plugin install https://github.com/shota-kamezawa/agent-toolkit/tree/main/skills/html-slides",
            "claude plugin install html-slides@agent-toolkit",
            "gh skill install shota-kamezawa/agent-toolkit html-slides",
            "apm install -g --target antigravity,claude html-slides@agent-toolkit",
        ):
            self.assertIn(token, pkg_readme)

    def test_skill_frontmatter_and_relative_links(self) -> None:
        text = SKILL_MD_PATH.read_text(encoding="utf-8")
        match = re.match(r"^---\n(.*?)\n---\n", text, re.DOTALL)
        self.assertIsNotNone(match, "SKILL.md must begin with YAML frontmatter")
        assert match is not None
        frontmatter = match.group(1)

        name_match = re.search(r"^name:\s*(.+)$", frontmatter, re.MULTILINE)
        self.assertIsNotNone(name_match, "YAML frontmatter must contain 'name'")
        assert name_match is not None
        self.assertEqual(name_match.group(1).strip(), "html-slides")

        desc_match = re.search(
            r"^description:\s*(.+)$", frontmatter, re.MULTILINE
        )
        self.assertIsNotNone(
            desc_match, "YAML frontmatter must contain 'description'"
        )
        assert desc_match is not None
        self.assertTrue(len(desc_match.group(1).strip()) > 0)

        # Verify all relative markdown links (./...) resolve to existing files
        rel_links = re.findall(r"\]\((\./[^)#]+)\)", text)
        self.assertIn("./assets/template.html", rel_links)
        self.assertIn("./scripts/export_pdf.py", rel_links)
        for rel in rel_links:
            target = (SKILL_DIR / rel).resolve()
            self.assertTrue(
                target.exists(), f"Broken relative link in SKILL.md: {rel}"
            )


class TestTemplateHtml(unittest.TestCase):
    def setUp(self) -> None:
        self.html = TEMPLATE_PATH.read_text(encoding="utf-8")

    def test_zero_external_cdn_and_valid_print_css(self) -> None:
        res = export_mod.analyze_html(self.html)
        self.assertTrue(res.ok, f"Unexpected HTML errors: {res.errors}")
        self.assertEqual(res.external_refs, [])
        self.assertGreaterEqual(res.slide_count, 4)
        self.assertTrue(res.has_at_page)
        self.assertTrue(res.has_media_print)
        self.assertNotIn("http://", self.html)
        self.assertNotIn("https://", self.html)

    def test_all_css_variables_have_fallbacks(self) -> None:
        # Match every var(...) call in CSS and assert it includes a fallback comma
        var_calls = re.findall(r"var\(([^)]+)\)", self.html)
        self.assertGreater(len(var_calls), 0)
        for expr in var_calls:
            self.assertIn(
                ",",
                expr,
                f"CSS variable missing fallback value: var({expr})",
            )
            fallback = expr.split(",", 1)[1].strip()
            self.assertTrue(
                len(fallback) > 0,
                f"CSS variable has empty fallback: var({expr})",
            )

    def test_1280x720_and_print_exact_16_9_structure(self) -> None:
        self.assertIn("width: 1280px;", self.html)
        self.assertIn("height: 720px;", self.html)
        self.assertIn("13.3333in 7.5in", self.html)
        self.assertIn("print-color-adjust: exact", self.html)
        self.assertIn("break-after: page", self.html)
        self.assertIn("break-after: auto", self.html)

    def test_interactive_controls_and_themes_present(self) -> None:
        for token in (
            "canvas-light",
            "canvas-dark",
            "ArrowRight",
            "ArrowLeft",
            "PageDown",
            "PageUp",
            "Home",
            "End",
            "Escape",
            "window.print()",
            "data-note",
            "data-time",
        ):
            self.assertIn(token, self.html)


class TestHtmlStaticAnalysis(unittest.TestCase):
    def test_detects_external_assets_across_tags_and_css(self) -> None:
        html = """<!DOCTYPE html>
<html>
<head>
  <link rel="stylesheet" href="https://cdn.example.com/app.css" />
  <script src="https://cdn.example.com/lib.js"></script>
  <style>
    @import url('https://fonts.googleapis.com/css2?family=Inter');
    .bg { background-image: url("http://example.com/bg.png"); }
    /* url("https://commented-out.example.com/ignored.png") */
  </style>
</head>
<body>
  <section class="slide">
    <a href="https://github.com/example/repo">Link is allowed</a>
    <img src="https://example.com/pic.png" />
    <div style="background: url(//cdn.example.com/inline.svg)"></div>
  </section>
</body>
</html>
"""
        res = export_mod.analyze_html(html)
        self.assertFalse(res.ok)
        self.assertEqual(res.slide_count, 1)
        joined = "\n".join(res.external_refs)
        self.assertIn("cdn.example.com/app.css", joined)
        self.assertIn("cdn.example.com/lib.js", joined)
        self.assertIn("fonts.googleapis.com", joined)
        self.assertIn("example.com/bg.png", joined)
        self.assertIn("example.com/pic.png", joined)
        self.assertIn("//cdn.example.com/inline.svg", joined)
        self.assertNotIn("github.com/example/repo", joined)
        self.assertNotIn("commented-out.example.com", joined)

        # allow_external downgrades error to warning
        res_allow = export_mod.analyze_html(html, allow_external=True)
        self.assertTrue(res_allow.ok)
        self.assertGreater(len(res_allow.warnings), 0)

    def test_zero_slides_fails_validation(self) -> None:
        html = "<!DOCTYPE html><html><body><div>no slide</div></body></html>"
        res = export_mod.analyze_html(html)
        self.assertFalse(res.ok)
        self.assertEqual(res.slide_count, 0)


class TestPdfInspectionAndBrowserHelpers(unittest.TestCase):
    def test_inspect_valid_16_9_pdf(self) -> None:
        pdf_bytes = _make_synthetic_pdf(page_count=6, width_pt=960.0, height_pt=540.0)
        res = export_mod.inspect_pdf_bytes(pdf_bytes, expected_pages=6)
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.page_count, 6)
        self.assertTrue(res.is_16_9)
        self.assertEqual(len(res.media_boxes), 6)

    def test_inspect_compressed_objstm_pdf(self) -> None:
        pdf_bytes = _make_synthetic_pdf(
            page_count=4, width_pt=960.0, height_pt=540.0, compress_objstm=True
        )
        res = export_mod.inspect_pdf_bytes(pdf_bytes, expected_pages=4)
        self.assertTrue(res.ok, res.errors)
        self.assertEqual(res.page_count, 4)
        self.assertTrue(res.is_16_9)

    def test_inspect_page_count_mismatch_fails(self) -> None:
        pdf_bytes = _make_synthetic_pdf(page_count=7, width_pt=960.0, height_pt=540.0)
        res = export_mod.inspect_pdf_bytes(pdf_bytes, expected_pages=6)
        self.assertFalse(res.ok)
        self.assertTrue(any("mismatch" in e.lower() for e in res.errors))

    def test_inspect_non_16_9_mediabox_fails(self) -> None:
        # Standard Letter portrait (612 x 792 pt)
        pdf_bytes = _make_synthetic_pdf(page_count=2, width_pt=612.0, height_pt=792.0)
        res = export_mod.inspect_pdf_bytes(pdf_bytes, expected_pages=2)
        self.assertFalse(res.ok)
        self.assertFalse(res.is_16_9)
        self.assertTrue(any("16:9" in e for e in res.errors))

    def test_inspect_empty_or_invalid_header_fails(self) -> None:
        self.assertFalse(export_mod.inspect_pdf_bytes(b"").ok)
        self.assertFalse(export_mod.inspect_pdf_bytes(b"NOT A PDF").ok)

    def test_build_chrome_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            html_path = Path(tmp) / "deck.html"
            pdf_path = Path(tmp) / "deck.pdf"
            cmd = export_mod.build_chrome_command(
                "/usr/bin/fake-chrome", html_path, pdf_path
            )
            self.assertEqual(cmd[0], "/usr/bin/fake-chrome")
            self.assertIn("--headless=new", cmd)
            self.assertIn("--disable-gpu", cmd)
            self.assertIn("--no-pdf-header-footer", cmd)
            self.assertIn(f"--print-to-pdf={pdf_path.resolve()}", cmd)
            self.assertEqual(cmd[-1], html_path.resolve().as_uri())

    def test_find_browser_env_and_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_bin = Path(tmp) / "chrome"
            fake_bin.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8")
            fake_bin.chmod(0o755)
            with mock.patch.dict(os.environ, {"CHROME_BIN": str(fake_bin)}, clear=True):
                self.assertEqual(export_mod.find_browser(), str(fake_bin))

        with mock.patch.dict(os.environ, {}, clear=True), \
            mock.patch.object(export_mod, "MACOS_BROWSER_CANDIDATES", ()), \
            mock.patch.object(export_mod, "PATH_BROWSER_CANDIDATES", ()):
            with self.assertRaises(export_mod.BrowserNotFoundError):
                export_mod.find_browser()


class TestExportPdfCli(unittest.TestCase):
    def test_cli_check_html_on_template(self) -> None:
        buf = io.StringIO()
        with mock.patch("sys.stdout", buf):
            rc = export_mod.main(["--check-html", "--json", str(TEMPLATE_PATH)])
        self.assertEqual(rc, 0)
        data = json.loads(buf.getvalue())
        self.assertTrue(data["ok"])
        self.assertEqual(data["html"]["external_refs"], [])
        self.assertGreaterEqual(data["html"]["slide_count"], 4)

    def test_cli_export_success_and_mismatch_with_mocked_browser(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            out_pdf = Path(tmp) / "out.pdf"
            template_slides = export_mod.check_html_file(TEMPLATE_PATH).slide_count

            def fake_run(cmd, **kwargs):
                # Write matching synthetic 16:9 PDF
                out_pdf.write_bytes(
                    _make_synthetic_pdf(page_count=template_slides)
                )
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            buf = io.StringIO()
            with mock.patch.object(export_mod, "find_browser", return_value="/fake/chrome"), \
                mock.patch.object(export_mod.subprocess, "run", side_effect=fake_run) as run_mock, \
                mock.patch("sys.stdout", buf):
                rc = export_mod.main(["--json", str(TEMPLATE_PATH), str(out_pdf)])

            self.assertEqual(rc, 0)
            run_mock.assert_called_once()
            cmd = run_mock.call_args[0][0]
            self.assertEqual(cmd[0], "/fake/chrome")
            self.assertIn("--headless=new", cmd)
            self.assertIn("--no-pdf-header-footer", cmd)
            data = json.loads(buf.getvalue())
            self.assertTrue(data["ok"])
            self.assertEqual(data["pdf"]["page_count"], template_slides)

            # Now simulate blank extra page -> non-zero exit code
            def fake_run_extra_page(cmd, **kwargs):
                out_pdf.write_bytes(
                    _make_synthetic_pdf(page_count=template_slides + 1)
                )
                return subprocess.CompletedProcess(cmd, 0, stdout="", stderr="")

            buf_err = io.StringIO()
            with mock.patch.object(export_mod, "find_browser", return_value="/fake/chrome"), \
                mock.patch.object(export_mod.subprocess, "run", side_effect=fake_run_extra_page), \
                mock.patch("sys.stdout", buf_err):
                rc_bad = export_mod.main(["--json", str(TEMPLATE_PATH), str(out_pdf)])

            self.assertEqual(rc_bad, 1)
            data_bad = json.loads(buf_err.getvalue())
            self.assertFalse(data_bad["ok"])


if __name__ == "__main__":
    unittest.main()
