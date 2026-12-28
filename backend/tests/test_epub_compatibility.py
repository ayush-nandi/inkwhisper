"""Regression tests for structurally inconsistent EPUBs (synthetic fixtures only).

Mirrors real-world EPUB 3 files (e.g., missing manifest entry referenced by
spine, missing cover, empty nav.xhtml, missing dc:title/dc:language,
lang="None" attributes) without including any copyrighted book text.
"""

from __future__ import annotations

import io
import logging
import zipfile

import pytest

from app.services.epub import parse_and_validate_epub
from app.services.epub_text import (
    CfiResolutionError,
    extract_full_book_text,
    extract_indexed_chapters,
    extract_text_up_to_cfi,
    resolve_reading_boundary,
)


def _build_epub(
    *,
    opf_path: str = "EPUB/content.opf",
    metadata_xml: str = "",
    manifest_xml: str = "",
    spine_xml: str = "",
    files: dict[str, bytes | str] | None = None,
) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("mimetype", "application/epub+zip")
        zf.writestr(
            "META-INF/container.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">'
                "<rootfiles>"
                f'<rootfile full-path="{opf_path}" media-type="application/oebps-package+xml"/>'
                "</rootfiles></container>"
            ),
        )
        opf_xml = (
            '<?xml version="1.0" encoding="UTF-8"?>'
            '<package version="3.0" xmlns="http://www.idpf.org/2007/opf">'
            f'<metadata xmlns:dc="http://purl.org/dc/elements/1.1/">{metadata_xml}</metadata>'
            f"<manifest>{manifest_xml}</manifest>"
            f"<spine>{spine_xml}</spine>"
            "</package>"
        )
        zf.writestr(opf_path, opf_xml)
        for path, content in (files or {}).items():
            zf.writestr(path, content)
    return buf.getvalue()


def _xhtml(body_html: str, *, lang: str | None = "None") -> str:
    lang_attr = f' lang="{lang}" xml:lang="{lang}"' if lang is not None else ""
    return (
        '<?xml version="1.0" encoding="UTF-8"?>'
        f'<html xmlns="http://www.w3.org/1999/xhtml"{lang_attr}>'
        "<head><title>Section</title></head>"
        f"<body>{body_html}</body></html>"
    )


def _build_inconsistent_epub() -> bytes:
    """Synthetic EPUB matching the Kafka on the Shore structural profile."""
    return _build_epub(
        opf_path="EPUB/content.opf",
        # Missing dc:title, dc:creator, and dc:language; dangling cover meta.
        metadata_xml='<meta name="cover" content="missing-cover-id"/>',
        # Spine references idref="cover" which has NO manifest entry.
        manifest_xml=(
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
            '<item id="p0" href="page_0.html" media-type="application/xhtml+xml"/>'
            '<item id="p1" href="page_1.html" media-type="application/xhtml+xml"/>'
            '<item id="p2" href="page_2.html" media-type="application/xhtml+xml"/>'
        ),
        spine_xml=(
            '<itemref idref="cover"/>'
            '<itemref idref="nav"/>'
            '<itemref idref="p0"/>'
            '<itemref idref="p1"/>'
            '<itemref idref="p2"/>'
        ),
        files={
            "EPUB/nav.xhtml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops">'
                '<head><title>Contents</title></head>'
                '<body><nav epub:type="toc"><ol></ol></nav></body></html>'
            ),
            "EPUB/page_0.html": _xhtml(
                "<h1>First Page</h1><p>This opening page contains readable prose about a boy leaving home.</p>",
                lang="None",
            ),
            "EPUB/page_1.html": _xhtml(
                "<p>This second page continues the journey through a quiet coastal library.</p>",
                lang="None",
            ),
            "EPUB/page_2.html": _xhtml(
                "<p>This third page closes the sample excerpt with clear narrative text.</p>",
                lang="None",
            ),
        },
    )


def test_inconsistent_epub_metadata_missing_cover_and_lang_none(caplog):
    caplog.set_level(logging.WARNING)
    epub_bytes = _build_inconsistent_epub()

    meta = parse_and_validate_epub(epub_bytes, "sample-novel.epub")
    assert meta.title == "sample-novel"  # graceful filename fallback
    assert meta.author is None
    assert meta.cover_bytes is None
    assert meta.cover_extension is None
    assert meta.metadata_language is None
    assert meta.detected_language == "en-IN"
    assert meta.language_detection_source == "text"
    assert any("idref=cover" in rec.message for rec in caplog.records)


def test_inconsistent_epub_explicit_none_language_metadata_is_not_fatal():
    epub_bytes = _build_epub(
        opf_path="EPUB/content.opf",
        metadata_xml="<dc:language>None</dc:language>",
        manifest_xml='<item id="p0" href="page_0.html" media-type="application/xhtml+xml"/>',
        spine_xml='<itemref idref="p0"/>',
        files={
            "EPUB/page_0.html": _xhtml(
                "<p>Sufficient English text to let content-based language detection work reliably.</p>",
                lang="None",
            )
        },
    )
    meta = parse_and_validate_epub(epub_bytes, "lang-none.epub")
    assert meta.detected_language == "en-IN"
    assert meta.language_detection_source == "text"


def test_inconsistent_epub_extracts_all_valid_pages_in_order_with_warnings(caplog):
    caplog.set_level(logging.WARNING)
    epub_bytes = _build_inconsistent_epub()

    extracted = extract_full_book_text(epub_bytes)
    assert extracted.chapters_included == 3
    idx0 = extracted.text.index("opening page")
    idx1 = extracted.text.index("second page")
    idx2 = extracted.text.index("third page")
    assert idx0 < idx1 < idx2
    assert any("idref=cover" in rec.message for rec in caplog.records)

    # Indexed chapters preserve EXACT original OPF spine indices (cover=0, nav=1, p0=2, p1=3, p2=4).
    chapters = extract_indexed_chapters(epub_bytes)
    assert [c.spine_index for c in chapters] == [2, 3, 4]
    assert [c.chapter_href for c in chapters] == ["page_0.html", "page_1.html", "page_2.html"]
    assert chapters[0].chapter_title == "First Page"  # heading fallback when nav.xhtml is empty


def test_inconsistent_epub_cfi_resolution_and_spoiler_safe_extraction():
    epub_bytes = _build_inconsistent_epub()
    # OPF structure: metadata=2, manifest=4, spine=6.
    # Spine children: cover=/2, nav=/4, p0=/6, p1=/8, p2=/10.
    # Target: p1 (/6/8), html/body/p/text() -> /4/2/1:25.
    cfi = "epubcfi(/6/8!/4/2/1:25)"
    res = extract_text_up_to_cfi(epub_bytes, cfi)
    assert res.chapter_href == "page_1.html"
    assert "opening page" in res.text
    assert "third page" not in res.text  # strictly spoiler-safe

    boundary = resolve_reading_boundary(epub_bytes, cfi)
    assert boundary.spine_index == 3
    assert boundary.chapter_href == "page_1.html"

    # Pointing a CFI directly at the missing cover itemref still raises cleanly.
    with pytest.raises(CfiResolutionError, match="missing from the manifest"):
        extract_text_up_to_cfi(epub_bytes, "epubcfi(/6/2!/4/2/1:0)")


def test_valid_normal_epub_behavior_unchanged():
    epub_bytes = _build_epub(
        opf_path="OEBPS/package.opf",
        metadata_xml=(
            "<dc:title>Normal Novel</dc:title>"
            "<dc:creator>Ada Author</dc:creator>"
            "<dc:language>en</dc:language>"
        ),
        manifest_xml=(
            '<item id="ch1" href="text/ch1.xhtml" media-type="application/xhtml+xml"/>'
            '<item id="ch2" href="text/ch2.xhtml" media-type="application/xhtml+xml"/>'
        ),
        spine_xml='<itemref idref="ch1"/><itemref idref="ch2"/>',
        files={
            "OEBPS/text/ch1.xhtml": _xhtml("<h1>Chapter One</h1><p>First chapter readable prose.</p>", lang="en"),
            "OEBPS/text/ch2.xhtml": _xhtml("<h1>Chapter Two</h1><p>Second chapter readable prose.</p>", lang="en"),
        },
    )
    meta = parse_and_validate_epub(epub_bytes, "normal.epub")
    assert meta.title == "Normal Novel"
    assert meta.author == "Ada Author"
    assert meta.detected_language == "en-IN"

    extracted = extract_full_book_text(epub_bytes)
    assert extracted.chapters_included == 2
    assert extracted.text.index("First chapter") < extracted.text.index("Second chapter")


def test_epub_with_malformed_chapter_skips_bad_and_keeps_valid(caplog):
    caplog.set_level(logging.WARNING)
    epub_bytes = _build_epub(
        opf_path="EPUB/content.opf",
        manifest_xml=(
            '<item id="good1" href="good1.html" media-type="application/xhtml+xml"/>'
            '<item id="bad" href="bad.html" media-type="application/xhtml+xml"/>'
            '<item id="missing" href="missing.html" media-type="application/xhtml+xml"/>'
            '<item id="good2" href="good2.html" media-type="application/xhtml+xml"/>'
        ),
        spine_xml=(
            '<itemref idref="good1"/>'
            '<itemref idref="bad"/>'
            '<itemref idref="missing"/>'
            '<itemref idref="good2"/>'
        ),
        files={
            "EPUB/good1.html": _xhtml("<p>Readable chapter one.</p>"),
            "EPUB/bad.html": b"<html broken unclosed",
            "EPUB/good2.html": _xhtml("<p>Readable chapter two.</p>"),
        },
    )
    extracted = extract_full_book_text(epub_bytes)
    assert extracted.chapters_included == 2
    assert "Readable chapter one." in extracted.text
    assert "Readable chapter two." in extracted.text
    assert any("bad.html" in rec.message for rec in caplog.records)
    assert any("missing.html" in rec.message for rec in caplog.records)


def test_epub_with_all_invalid_documents_raises_controlled_error():
    epub_bytes = _build_epub(
        opf_path="EPUB/content.opf",
        manifest_xml=(
            '<item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>'
            '<item id="missing" href="missing.html" media-type="application/xhtml+xml"/>'
        ),
        spine_xml=(
            '<itemref idref="cover"/>'
            '<itemref idref="nav"/>'
            '<itemref idref="missing"/>'
        ),
        files={
            "EPUB/nav.xhtml": (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<html xmlns="http://www.w3.org/1999/xhtml"><head/><body><nav><ol/></nav></body></html>'
            )
        },
    )
    # Upload metadata validation does not crash.
    meta = parse_and_validate_epub(epub_bytes, "broken.epub")
    assert meta.title == "broken"

    # Full-book extraction raises a clear controlled error rather than empty success.
    with pytest.raises(CfiResolutionError, match="No readable story text"):
        extract_full_book_text(epub_bytes)

    assert extract_indexed_chapters(epub_bytes) == []
