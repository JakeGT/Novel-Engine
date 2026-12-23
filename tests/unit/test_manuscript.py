"""Unit tests for the deterministic Manuscript Compiler & 5 export formats (ADR-031, WRT-006)."""

from __future__ import annotations

import io
import xml.etree.ElementTree as ET
import zipfile

import pytest
from docx import Document

from backend.domain.manuscript import (
    FrontMatter,
    ManuscriptSceneInput,
    TkPresentError,
    compile_manuscript,
    escape_latex,
    export_docx,
    export_epub,
    export_latex,
    export_markdown,
    safe_export_filename,
)

pytestmark = pytest.mark.unit


def _sample_scenes() -> list[ManuscriptSceneInput]:
    return [
        ManuscriptSceneInput(
            plan_id="s1",
            scene_number=1,
            title="Lantern Quay",
            arc_id="a1",
            arc_title="Part One: Fog",
            beat_id="b1",
            beat_title="Arrival at Saltmere",
            pov_name="Mara Voss",
            raw_content=(
                '@"Mara Voss" met @Tobin at [[Lantern Harbor]] — 100% ready & waiting [TK: add ship].\n\n'
                "She paid $5 for the brass key #2_alpha {test} ~ ^ \\ end."
            ),
        ),
        ManuscriptSceneInput(
            plan_id="s2",
            scene_number=2,
            title="Salt Cellar",
            arc_id="a1",
            arc_title="Part One: Fog",
            beat_id="b1",
            beat_title="Arrival at Saltmere",
            pov_name="Tobin Hale",
            raw_content="The iron latch groaned.\n\nNo one answered.",
        ),
        ManuscriptSceneInput(
            plan_id="s3",
            scene_number=3,
            title="High Water",
            arc_id="a2",
            arc_title="Part Two: Flood",
            beat_id="b2",
            beat_title="The Escape",
            pov_name="Mara Voss",
            raw_content="Rain hammered the hull as the tide rose.",
        ),
    ]


def test_compile_manuscript_groupings_mark_stripping_and_tk_preflight() -> None:
    fm = FrontMatter(title="The Lantern Ledger", author_name="Jane Doe")

    # refuse_if_present blocks export when [TK] remains
    with pytest.raises(TkPresentError):
        compile_manuscript(_sample_scenes(), front_matter=fm, tk_mode="refuse_if_present")

    # beats_as_chapters groups s1+s2 under b1, s3 under b2
    by_beat = compile_manuscript(
        _sample_scenes(), front_matter=fm, grouping="beats_as_chapters", tk_mode="strip"
    )
    assert len(by_beat.chapters) == 2
    assert by_beat.chapters[0].title == "Arrival at Saltmere"
    assert len(by_beat.chapters[0].scenes) == 2
    assert by_beat.chapters[0].part_title == "Part One: Fog"
    # Story marks and [TK] both stripped cleanly
    prose1 = by_beat.chapters[0].scenes[0].plain_prose
    assert "@" not in prose1
    assert "[[" not in prose1
    assert "[TK" not in prose1
    assert "Mara Voss met Tobin at Lantern Harbor" in prose1

    # arcs_as_chapters groups by arc
    by_arc = compile_manuscript(
        _sample_scenes(), front_matter=fm, grouping="arcs_as_chapters", tk_mode="keep"
    )
    assert len(by_arc.chapters) == 2
    assert by_arc.chapters[0].title == "Part One: Fog"
    assert by_arc.tk_count == 1

    # scenes_as_chapters gives one chapter per written scene
    by_scene = compile_manuscript(
        _sample_scenes(), front_matter=fm, grouping="scenes_as_chapters", tk_mode="strip"
    )
    assert len(by_scene.chapters) == 3


def test_export_markdown_docx_shunn_epub_and_latex_produce_valid_outputs() -> None:
    fm = FrontMatter(
        title="The Lantern Ledger",
        subtitle="A Saltmere Novel",
        author_name="Jane Doe",
        epigraph="Keep your lamps dry.",
    )
    compiled = compile_manuscript(
        _sample_scenes(), front_matter=fm, grouping="beats_as_chapters", tk_mode="strip"
    )

    # 1. Markdown
    md = export_markdown(compiled).decode("utf-8")
    assert md.startswith("# The Lantern Ledger")
    assert "## Part One: Fog" in md
    assert "### Chapter 1: Arrival at Saltmere" in md
    assert "* * *" in md

    # 2. DOCX Clean round-trip via python-docx
    docx_clean = export_docx(compiled, preset="clean")
    doc_c = Document(io.BytesIO(docx_clean))
    joined_c = "\n".join(p.text for p in doc_c.paragraphs)
    assert "The Lantern Ledger" in joined_c
    assert "Chapter 1: Arrival at Saltmere" in joined_c
    assert "Mara Voss met Tobin at Lantern Harbor" in joined_c

    # 3. DOCX Shunn Standard Manuscript Format
    docx_shunn = export_docx(compiled, preset="shunn")
    doc_s = Document(io.BytesIO(docx_shunn))
    joined_s = "\n".join(p.text for p in doc_s.paragraphs)
    assert "THE LANTERN LEDGER" in joined_s
    assert "###" in joined_s
    header_text = doc_s.sections[0].header.paragraphs[0].text
    assert "DOE / THE LANTERN LEDGER" in header_text

    # 4. EPUB 3 valid ZIP structure (mimetype first and uncompressed, valid XML in all docs)
    epub_bytes = export_epub(compiled)
    with zipfile.ZipFile(io.BytesIO(epub_bytes), "r") as zf:
        names = zf.namelist()
        assert names[0] == "mimetype"
        info = zf.getinfo("mimetype")
        assert info.compress_type == zipfile.ZIP_STORED
        assert zf.read("mimetype") == b"application/epub+zip"
        for required in (
            "META-INF/container.xml",
            "OEBPS/content.opf",
            "OEBPS/nav.xhtml",
            "OEBPS/styles.css",
            "OEBPS/titlepage.xhtml",
            "OEBPS/chapter_001.xhtml",
            "OEBPS/chapter_002.xhtml",
        ):
            assert required in names
            if required.endswith((".xml", ".opf", ".xhtml")):
                ET.fromstring(zf.read(required))

    # 5. LaTeX escaping of all 10 special characters & book structure
    escaped = escape_latex(r"$100 % & _ # { } ~ ^ \ —")
    for token in (
        r"\$",
        r"\%",
        r"\&",
        r"\_",
        r"\#",
        r"\{",
        r"\}",
        r"\textasciitilde{}",
        r"\textasciicircum{}",
        r"\textbackslash{}",
        "---",
    ):
        assert token in escaped

    tex = export_latex(compiled, document_class="memoir").decode("utf-8")
    assert r"\documentclass[11pt,openany]{memoir}" in tex
    assert r"\frontmatter" in tex and r"\mainmatter" in tex
    assert r"\part{Part One: Fog}" in tex
    assert r"\chapter{Arrival at Saltmere}" in tex
    assert r"\scenebreak" in tex
    assert r"100\%" in tex and r"\$5" in tex and r"\#2\_alpha" in tex

    # Safe filename sanitization
    assert (
        safe_export_filename("The Lantern Ledger!! / Draft", "epub")
        == "the-lantern-ledger-draft.epub"
    )
    assert (
        safe_export_filename("The Lantern Ledger", "docx_manuscript")
        == "the-lantern-ledger-manuscript.docx"
    )


def test_stripping_a_placeholder_only_scene_leaves_no_blank_chapter():
    from dataclasses import replace

    scenes = _sample_scenes()[:2]
    scenes[0] = replace(scenes[0], raw_content="[TK: write later]")
    result = compile_manuscript(
        scenes,
        front_matter=FrontMatter(title="Test"),
        grouping="scenes_as_chapters",
        tk_mode="strip",
    )
    assert result.tk_count == 1
    assert result.written_scenes == len(result.chapters) == 1
    assert result.chapters[0].scenes[0].plan_id == scenes[1].plan_id
