#!/usr/bin/env python3
"""Export self-contained 16:9 HTML slides to PDF and verify output integrity.

Uses only the Python 3.9+ standard library and a local Chromium-based browser
for headless PDF rendering.
"""

import argparse
from dataclasses import asdict, dataclass, field
from html.parser import HTMLParser
import json
import os
from pathlib import Path
import re
import shutil
import subprocess
import sys
from typing import Dict, List, Optional, Sequence, Tuple
import zlib

TARGET_ASPECT_RATIO = 16.0 / 9.0
DEFAULT_ASPECT_TOLERANCE = 0.02
DEFAULT_TIMEOUT_SECONDS = 60

MACOS_BROWSER_CANDIDATES: Tuple[str, ...] = (
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
    "/Applications/Google Chrome Canary.app/Contents/MacOS/Google Chrome Canary",
    "/Applications/Brave Browser.app/Contents/MacOS/Brave Browser",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
)

PATH_BROWSER_CANDIDATES: Tuple[str, ...] = (
    "google-chrome",
    "google-chrome-stable",
    "chromium",
    "chromium-browser",
    "chrome",
    "msedge",
    "brave-browser",
)

EXTERNAL_URL_RE = re.compile(r"^(?:https?:)?//", re.IGNORECASE)
CSS_COMMENT_RE = re.compile(r"/\*.*?\*/", re.DOTALL)
CSS_URL_RE = re.compile(
    r"""url\(\s*(['"]?)([^)'"]+)\1\s*\)""",
    re.IGNORECASE,
)
CSS_IMPORT_RE = re.compile(
    r"""@import\s+(?:url\(\s*)?(['"])([^'"]+)\1""",
    re.IGNORECASE,
)
AT_PAGE_RE = re.compile(r"@page\b", re.IGNORECASE)
MEDIA_PRINT_RE = re.compile(r"@media[^{]*\bprint\b", re.IGNORECASE)

PDF_PAGE_TYPE_RE = re.compile(rb"/Type\s*/Page(?![A-Za-z0-9_])")
PDF_PAGES_DICT_RE = re.compile(
    rb"<<[^>]*?/Type\s*/Pages\b[^>]*?>>", re.DOTALL
)
PDF_COUNT_RE = re.compile(rb"/Count\s+(\d+)")
PDF_MEDIABOX_RE = re.compile(
    rb"/MediaBox\s*\[\s*"
    rb"([+-]?\d+(?:\.\d+)?)\s+"
    rb"([+-]?\d+(?:\.\d+)?)\s+"
    rb"([+-]?\d+(?:\.\d+)?)\s+"
    rb"([+-]?\d+(?:\.\d+)?)\s*\]"
)
PDF_OBJSTM_RE = re.compile(
    rb"<<(?P<dict>(?:(?!(?:<<|>>)).)*?/Type\s*/ObjStm\b(?:(?!(?:<<|>>)).)*?)>>"
    rb"\s*stream\r?\n(?P<stream>.*?)\r?\nendstream",
    re.DOTALL,
)

NON_ASSET_LINK_RELS = frozenset(
    {"alternate", "author", "canonical", "help", "license", "next", "prev"}
)

TAG_ASSET_ATTRS: Dict[str, Tuple[str, ...]] = {
    "script": ("src",),
    "img": ("src", "srcset"),
    "source": ("src", "srcset"),
    "iframe": ("src",),
    "video": ("src", "poster"),
    "audio": ("src",),
    "embed": ("src",),
    "object": ("data",),
    "image": ("href", "xlink:href"),
}


class BrowserNotFoundError(RuntimeError):
    """Raised when no usable Chromium-based browser can be found."""


@dataclass
class HtmlCheckResult:
    slide_count: int = 0
    external_refs: List[str] = field(default_factory=list)
    has_at_page: bool = False
    has_media_print: bool = False
    errors: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0


@dataclass
class PdfInspectionResult:
    file_size: int = 0
    page_count: int = 0
    media_boxes: List[Tuple[float, float]] = field(default_factory=list)
    aspect_ratios: List[float] = field(default_factory=list)
    is_16_9: bool = False
    errors: List[str] = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return len(self.errors) == 0


def _is_external_url(value: str) -> bool:
    return bool(EXTERNAL_URL_RE.match(value.strip()))


def _extract_css_external_refs(css_text: str) -> List[str]:
    cleaned = CSS_COMMENT_RE.sub("", css_text)
    refs: List[str] = []
    for match in CSS_IMPORT_RE.finditer(cleaned):
        url = match.group(2).strip()
        if _is_external_url(url):
            refs.append(f"css @import: {url}")
    for match in CSS_URL_RE.finditer(cleaned):
        url = match.group(2).strip()
        if _is_external_url(url):
            refs.append(f"css url(): {url}")
    return refs


def _extract_srcset_external_refs(tag: str, srcset: str) -> List[str]:
    refs: List[str] = []
    for entry in srcset.split(","):
        parts = entry.strip().split()
        if parts and _is_external_url(parts[0]):
            refs.append(f"<{tag} srcset>: {parts[0]}")
    return refs


class _SlideHtmlParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.slide_count = 0
        self.external_refs: List[str] = []
        self._in_style = False
        self._style_chunks: List[str] = []

    @property
    def combined_css(self) -> str:
        return "\n".join(self._style_chunks)

    def handle_starttag(
        self, tag: str, attrs: List[Tuple[str, Optional[str]]]
    ) -> None:
        tag_lower = tag.lower()
        attr_map: Dict[str, str] = {}
        for k, v in attrs:
            if k is not None and v is not None:
                attr_map[k.lower()] = v

        classes = attr_map.get("class", "").split()
        if "slide" in classes:
            self.slide_count += 1

        if tag_lower == "style":
            self._in_style = True

        if tag_lower == "link":
            href = attr_map.get("href", "").strip()
            rel_tokens = set(attr_map.get("rel", "").lower().split())
            if href and _is_external_url(href):
                if not rel_tokens or not rel_tokens.issubset(NON_ASSET_LINK_RELS):
                    self.external_refs.append(f"<link href>: {href}")
        elif tag_lower in TAG_ASSET_ATTRS:
            for attr_name in TAG_ASSET_ATTRS[tag_lower]:
                val = attr_map.get(attr_name, "").strip()
                if not val:
                    continue
                if attr_name == "srcset":
                    self.external_refs.extend(
                        _extract_srcset_external_refs(tag_lower, val)
                    )
                elif _is_external_url(val):
                    self.external_refs.append(f"<{tag_lower} {attr_name}>: {val}")

        inline_style = attr_map.get("style", "")
        if inline_style:
            self.external_refs.extend(_extract_css_external_refs(inline_style))

    def handle_endtag(self, tag: str) -> None:
        if tag.lower() == "style":
            self._in_style = False

    def handle_data(self, data: str) -> None:
        if self._in_style:
            self._style_chunks.append(data)


def analyze_html(
    html_text: str, allow_external: bool = False
) -> HtmlCheckResult:
    """Statically inspect HTML slides for .slide count, external assets, and print CSS."""
    parser = _SlideHtmlParser()
    parser.feed(html_text)
    parser.close()

    css_text = parser.combined_css
    external_refs = list(parser.external_refs)
    external_refs.extend(_extract_css_external_refs(css_text))

    # Preserve order while deduplicating
    deduped_refs = list(dict.fromkeys(external_refs))

    cleaned_css = CSS_COMMENT_RE.sub("", css_text)
    has_at_page = bool(AT_PAGE_RE.search(cleaned_css))
    has_media_print = bool(MEDIA_PRINT_RE.search(cleaned_css))

    errors: List[str] = []
    warnings: List[str] = []

    if parser.slide_count == 0:
        errors.append("No elements with class 'slide' were found in the HTML.")

    if deduped_refs:
        msg = (
            f"Found {len(deduped_refs)} external asset reference(s): "
            + ", ".join(deduped_refs)
        )
        if allow_external:
            warnings.append(msg)
        else:
            errors.append(msg)

    if not has_at_page:
        warnings.append("Missing '@page' rule in <style>; PDF page size may not be 16:9.")
    if not has_media_print:
        warnings.append(
            "Missing '@media print' block in <style>; UI controls may appear in PDF."
        )

    return HtmlCheckResult(
        slide_count=parser.slide_count,
        external_refs=deduped_refs,
        has_at_page=has_at_page,
        has_media_print=has_media_print,
        errors=errors,
        warnings=warnings,
    )


def check_html_file(
    html_path: Path, allow_external: bool = False
) -> HtmlCheckResult:
    html_text = html_path.read_text(encoding="utf-8")
    return analyze_html(html_text, allow_external=allow_external)


def _is_executable_file(path_str: str) -> bool:
    return os.path.isfile(path_str) and os.access(path_str, os.X_OK)


def find_browser(explicit: Optional[str] = None) -> str:
    """Locate a Chromium-based browser executable."""
    if explicit:
        resolved = shutil.which(explicit) or explicit
        if _is_executable_file(resolved):
            return resolved
        raise BrowserNotFoundError(
            f"Specified browser is not executable: {explicit}"
        )

    env_browser = os.environ.get("CHROME_BIN", "").strip()
    if env_browser:
        resolved = shutil.which(env_browser) or env_browser
        if _is_executable_file(resolved):
            return resolved
        raise BrowserNotFoundError(
            f"CHROME_BIN is set but not executable: {env_browser}"
        )

    for candidate in MACOS_BROWSER_CANDIDATES:
        if _is_executable_file(candidate):
            return candidate

    for name in PATH_BROWSER_CANDIDATES:
        found = shutil.which(name)
        if found and _is_executable_file(found):
            return found

    raise BrowserNotFoundError(
        "No Chromium-based browser (Google Chrome, Chromium, Brave, or Microsoft Edge) "
        "was found. Install Google Chrome or set CHROME_BIN=/path/to/chrome "
        "(or pass --browser PATH)."
    )


def build_chrome_command(
    browser: str,
    html_path: Path,
    pdf_path: Path,
) -> List[str]:
    """Build headless Chromium CLI arguments for 16:9 PDF export."""
    return [
        browser,
        "--headless=new",
        "--disable-gpu",
        "--no-pdf-header-footer",
        f"--print-to-pdf={pdf_path.resolve()}",
        html_path.resolve().as_uri(),
    ]


def _collect_pdf_searchable_buffers(pdf_bytes: bytes) -> List[bytes]:
    """Return raw PDF bytes plus decompressed FlateDecode ObjStm payloads."""
    buffers: List[bytes] = [pdf_bytes]
    for match in PDF_OBJSTM_RE.finditer(pdf_bytes):
        dict_bytes = match.group("dict")
        stream_bytes = match.group("stream")
        if b"/FlateDecode" in dict_bytes:
            try:
                buffers.append(zlib.decompress(stream_bytes))
            except zlib.error:
                pass
        else:
            buffers.append(stream_bytes)
    return buffers


def inspect_pdf_bytes(
    pdf_bytes: bytes,
    expected_pages: Optional[int] = None,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> PdfInspectionResult:
    """Parse PDF bytes with stdlib to verify page count, MediaBox 16:9 ratio, and size."""
    file_size = len(pdf_bytes)
    errors: List[str] = []

    if file_size == 0:
        return PdfInspectionResult(
            file_size=0,
            errors=["PDF file is empty (0 bytes)."],
        )

    if not pdf_bytes.startswith(b"%PDF-"):
        return PdfInspectionResult(
            file_size=file_size,
            errors=["File does not start with a valid '%PDF-' header."],
        )

    buffers = _collect_pdf_searchable_buffers(pdf_bytes)
    combined = b"\n".join(buffers)

    # Count individual page objects (/Type /Page, excluding /Type /Pages)
    page_count = len(PDF_PAGE_TYPE_RE.findall(combined))
    if page_count == 0:
        counts = [
            int(c.group(1))
            for pages_dict in PDF_PAGES_DICT_RE.findall(combined)
            for c in PDF_COUNT_RE.finditer(pages_dict)
        ]
        if counts:
            page_count = max(counts)

    media_boxes: List[Tuple[float, float]] = []
    aspect_ratios: List[float] = []
    for match in PDF_MEDIABOX_RE.finditer(combined):
        x0 = float(match.group(1))
        y0 = float(match.group(2))
        x1 = float(match.group(3))
        y1 = float(match.group(4))
        width = abs(x1 - x0)
        height = abs(y1 - y0)
        media_boxes.append((width, height))
        if height > 0:
            aspect_ratios.append(width / height)
        else:
            aspect_ratios.append(0.0)

    if page_count == 0:
        errors.append("Could not detect any PDF pages (/Type /Page or /Count).")

    if expected_pages is not None and page_count != expected_pages:
        errors.append(
            f"PDF page count mismatch: expected {expected_pages} (HTML slides), "
            f"got {page_count} (check for blank pages or broken page breaks)."
        )

    if not media_boxes:
        is_16_9 = False
        errors.append("No /MediaBox entries found in PDF.")
    else:
        bad_boxes: List[str] = []
        for idx, ((w, h), ratio) in enumerate(
            zip(media_boxes, aspect_ratios), start=1
        ):
            if abs(ratio - TARGET_ASPECT_RATIO) > aspect_tolerance:
                bad_boxes.append(
                    f"box #{idx}: {w:.2f}x{h:.2f}pt (ratio {ratio:.4f}, expected {TARGET_ASPECT_RATIO:.4f})"
                )
        is_16_9 = len(bad_boxes) == 0
        if not is_16_9:
            errors.append(
                "PDF MediaBox is not 16:9: " + "; ".join(bad_boxes)
            )

    return PdfInspectionResult(
        file_size=file_size,
        page_count=page_count,
        media_boxes=media_boxes,
        aspect_ratios=aspect_ratios,
        is_16_9=is_16_9,
        errors=errors,
    )


def verify_pdf_file(
    pdf_path: Path,
    expected_pages: Optional[int] = None,
    aspect_tolerance: float = DEFAULT_ASPECT_TOLERANCE,
) -> PdfInspectionResult:
    if not pdf_path.is_file():
        return PdfInspectionResult(
            errors=[f"PDF file not found: {pdf_path}"]
        )
    return inspect_pdf_bytes(
        pdf_path.read_bytes(),
        expected_pages=expected_pages,
        aspect_tolerance=aspect_tolerance,
    )


def export_html_to_pdf(
    html_path: Path,
    pdf_path: Path,
    browser: str,
    timeout: int = DEFAULT_TIMEOUT_SECONDS,
) -> subprocess.CompletedProcess:
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    cmd = build_chrome_command(browser, html_path, pdf_path)
    return subprocess.run(
        cmd,
        capture_output=True,
        text=True,
        timeout=timeout,
        check=False,
    )


def parse_args(argv: Optional[Sequence[str]] = None) -> argparse.Namespace:
    parser = argparse.ArgumentParser(
        description=(
            "Export self-contained 16:9 HTML slides to PDF via headless Chromium "
            "and verify page count, 16:9 MediaBox ratio, and zero external assets."
        )
    )
    parser.add_argument(
        "input_html",
        nargs="?",
        help="Path to the source HTML slide deck.",
    )
    parser.add_argument(
        "output_pdf",
        nargs="?",
        help="Path to write the output PDF (defaults to <input_stem>.pdf).",
    )
    parser.add_argument(
        "--check-html",
        action="store_true",
        help="Run static HTML checks only (external assets, .slide count, print CSS) without exporting PDF.",
    )
    parser.add_argument(
        "--verify-only",
        metavar="PDF_PATH",
        help="Verify an existing PDF file without running a browser.",
    )
    parser.add_argument(
        "--expected-pages",
        type=int,
        default=None,
        help="Expected number of PDF pages (defaults to HTML .slide count).",
    )
    parser.add_argument(
        "--browser",
        default=None,
        help="Explicit path or command name for Chromium-based browser (overrides CHROME_BIN).",
    )
    parser.add_argument(
        "--allow-external",
        action="store_true",
        help="Downgrade external http(s) asset references from error to warning.",
    )
    parser.add_argument(
        "--timeout",
        type=int,
        default=DEFAULT_TIMEOUT_SECONDS,
        help=f"Browser export timeout in seconds (default: {DEFAULT_TIMEOUT_SECONDS}).",
    )
    parser.add_argument(
        "--json",
        action="store_true",
        dest="as_json",
        help="Print structured verification output as JSON.",
    )
    return parser.parse_args(argv)


def _emit(payload: Dict[str, object], as_json: bool, lines: Sequence[str]) -> None:
    if as_json:
        print(json.dumps(payload, ensure_ascii=False, indent=2))
    else:
        for line in lines:
            print(line)


def main(argv: Optional[Sequence[str]] = None) -> int:
    args = parse_args(argv)

    # Mode 1: Verify an existing PDF only
    if args.verify_only:
        pdf_path = Path(args.verify_only)
        pdf_res = verify_pdf_file(pdf_path, expected_pages=args.expected_pages)
        lines = [
            f"PDF: {pdf_path}",
            f"Size: {pdf_res.file_size} bytes",
            f"Pages: {pdf_res.page_count}",
            f"16:9 MediaBox: {'OK' if pdf_res.is_16_9 else 'NG'}",
        ]
        for err in pdf_res.errors:
            lines.append(f"ERROR: {err}")
        _emit(
            {"mode": "verify-only", "ok": pdf_res.ok, "pdf": asdict(pdf_res)},
            args.as_json,
            lines,
        )
        return 0 if pdf_res.ok else 1

    if not args.input_html:
        print(
            "ERROR: input_html is required unless --verify-only is specified.",
            file=sys.stderr,
        )
        return 2

    html_path = Path(args.input_html)
    if not html_path.is_file():
        print(f"ERROR: Input HTML file not found: {html_path}", file=sys.stderr)
        return 2

    html_res = check_html_file(html_path, allow_external=args.allow_external)

    # Mode 2: HTML static check only
    if args.check_html:
        lines = [
            f"HTML: {html_path}",
            f"Slides (.slide): {html_res.slide_count}",
            f"External asset refs: {len(html_res.external_refs)}",
            f"@page rule: {'OK' if html_res.has_at_page else 'MISSING'}",
            f"@media print: {'OK' if html_res.has_media_print else 'MISSING'}",
        ]
        for warn in html_res.warnings:
            lines.append(f"WARNING: {warn}")
        for err in html_res.errors:
            lines.append(f"ERROR: {err}")
        _emit(
            {"mode": "check-html", "ok": html_res.ok, "html": asdict(html_res)},
            args.as_json,
            lines,
        )
        return 0 if html_res.ok else 1

    if not html_res.ok:
        lines = [f"HTML validation failed for {html_path}:"]
        for err in html_res.errors:
            lines.append(f"ERROR: {err}")
        _emit(
            {"mode": "export", "ok": False, "html": asdict(html_res)},
            args.as_json,
            lines,
        )
        return 1

    pdf_path = (
        Path(args.output_pdf)
        if args.output_pdf
        else html_path.with_suffix(".pdf")
    )

    try:
        browser = find_browser(explicit=args.browser)
    except BrowserNotFoundError as exc:
        print(f"ERROR: {exc}", file=sys.stderr)
        return 2

    try:
        proc = export_html_to_pdf(
            html_path=html_path,
            pdf_path=pdf_path,
            browser=browser,
            timeout=args.timeout,
        )
    except subprocess.TimeoutExpired:
        print(
            f"ERROR: Browser PDF export timed out after {args.timeout}s.",
            file=sys.stderr,
        )
        return 2
    except OSError as exc:
        print(f"ERROR: Failed to launch browser '{browser}': {exc}", file=sys.stderr)
        return 2

    if proc.returncode != 0:
        detail = (proc.stderr or proc.stdout or "").strip()
        print(
            f"ERROR: Browser exited with code {proc.returncode}: {detail}",
            file=sys.stderr,
        )
        return 2

    expected_pages = (
        args.expected_pages
        if args.expected_pages is not None
        else html_res.slide_count
    )
    pdf_res = verify_pdf_file(pdf_path, expected_pages=expected_pages)

    lines = [
        f"HTML: {html_path} ({html_res.slide_count} slides)",
        f"Browser: {browser}",
        f"PDF: {pdf_path} ({pdf_res.file_size} bytes, {pdf_res.page_count} pages)",
        f"16:9 MediaBox: {'OK' if pdf_res.is_16_9 else 'NG'}",
    ]
    for warn in html_res.warnings:
        lines.append(f"WARNING: {warn}")
    for err in pdf_res.errors:
        lines.append(f"ERROR: {err}")

    _emit(
        {
            "mode": "export",
            "ok": pdf_res.ok,
            "browser": browser,
            "output_pdf": str(pdf_path),
            "html": asdict(html_res),
            "pdf": asdict(pdf_res),
        },
        args.as_json,
        lines,
    )
    return 0 if pdf_res.ok else 1


if __name__ == "__main__":
    sys.exit(main())
