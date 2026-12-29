"""Deterministic Manuscript Compiler and five publication/typesetting exporters (ADR-031, WRT-006).

Pure, zero-token domain logic compiling reading-order scenes into a structured
``CompiledManuscript`` and rendering:
1. Markdown (``.md``)
2. DOCX — Clean Book Layout (``.docx``)
3. DOCX — Shunn Standard Manuscript Format (``.docx``)
4. EPUB 3 (``.epub``, stdlib ``zipfile``, uncompressed ``mimetype`` first)
5. LaTeX (``.tex``, ``book`` or ``memoir`` class with complete special-char escaping)
"""

from __future__ import annotations

import io
import re
import uuid
import xml.sax.saxutils as xml_utils
import zipfile
from collections.abc import Sequence
from dataclasses import dataclass, field
from datetime import UTC, datetime
from typing import Literal

from backend.domain.errors import ValidationError
from backend.domain.tk_markers import TkMarker, scan_tk_markers, strip_story_marks, strip_tk_markers

ChapterGrouping = Literal["beats_as_chapters", "arcs_as_chapters", "scenes_as_chapters"]
TkExportMode = Literal["keep", "strip", "refuse_if_present"]
ExportFormat = Literal["markdown", "docx", "docx_manuscript", "epub", "latex"]
LatexDocClass = Literal["book", "memoir"]

MIME_TYPES: dict[ExportFormat, str] = {
    "markdown": "text/markdown; charset=utf-8",
    "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "docx_manuscript": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
    "epub": "application/epub+zip",
    "latex": "application/x-tex; charset=utf-8",
}

FILE_EXTENSIONS: dict[ExportFormat, str] = {
    "markdown": "md",
    "docx": "docx",
    "docx_manuscript": "docx",
    "epub": "epub",
    "latex": "tex",
}


class TkPresentError(ValidationError):
    """Raised when exporting with ``tk_mode='refuse_if_present'`` and ``[TK]`` markers remain."""

    code = "tk_markers_present"
    title = "Unfinished placeholders remain"


@dataclass(frozen=True)
class FrontMatter:
    title: str
    subtitle: str = ""
    author_name: str = ""
    epigraph: str = ""


@dataclass(frozen=True)
class ManuscriptSceneInput:
    plan_id: str
    scene_number: int
    title: str
    arc_id: str | None = None
    arc_title: str | None = None
    beat_id: str | None = None
    beat_title: str | None = None
    pov_name: str | None = None
    source_id: str | None = None
    version_id: str | None = None
    raw_content: str = ""


@dataclass(frozen=True)
class CompiledScene:
    plan_id: str
    scene_number: int
    title: str
    arc_id: str | None
    arc_title: str | None
    beat_id: str | None
    beat_title: str | None
    pov_name: str | None
    source_id: str | None
    version_id: str | None
    plain_prose: str
    paragraphs: tuple[str, ...]
    words: int
    tk_markers: tuple[TkMarker, ...] = field(default_factory=tuple)


@dataclass(frozen=True)
class CompiledChapter:
    number: int
    title: str
    part_title: str | None
    scenes: tuple[CompiledScene, ...]
    words: int


@dataclass(frozen=True)
class CompiledManuscript:
    front_matter: FrontMatter
    branch_id: str | None
    grouping: ChapterGrouping
    scene_break: str
    chapters: tuple[CompiledChapter, ...]
    total_scenes: int
    written_scenes: int
    total_words: int
    tk_count: int


def _split_paragraphs(prose: str) -> tuple[str, ...]:
    """Split prose on blank lines into clean non-empty paragraphs."""
    if not prose.strip():
        return ()
    chunks = re.split(r"\n\s*\n+", prose.strip())
    return tuple(" ".join(chunk.split()) for chunk in chunks if chunk.strip())


_XML_ILLEGAL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f\ud800-\udfff\ufffe\uffff]")


def _strip_xml_illegal(text: str) -> str:
    """Remove XML 1.0 illegal control characters and unpaired surrogates."""
    return _XML_ILLEGAL_RE.sub("", text)


def _clean_front_matter(fm: FrontMatter) -> FrontMatter:
    return FrontMatter(
        title=_strip_xml_illegal(fm.title).strip() or "Untitled Manuscript",
        subtitle=_strip_xml_illegal(fm.subtitle).strip(),
        author_name=_strip_xml_illegal(fm.author_name).strip(),
        epigraph=_strip_xml_illegal(fm.epigraph).strip(),
    )


def compile_manuscript(
    scenes: Sequence[ManuscriptSceneInput],
    *,
    front_matter: FrontMatter,
    branch_id: str | None = None,
    grouping: ChapterGrouping = "beats_as_chapters",
    tk_mode: TkExportMode = "keep",
    scene_break: str = "* * *",
    include_unwritten: bool = False,
) -> CompiledManuscript:
    """Compile reading-order scenes into chapters with mark stripping and [TK] pre-flight.

    ``CompiledScene.tk_markers`` offsets are computed against ``CompiledScene.plain_prose``
    (or against unmarked prose prior to stripping when ``tk_mode == 'strip'``).
    """
    clean_fm = _clean_front_matter(front_matter)
    compiled_scenes: list[CompiledScene] = []
    total_tk = 0

    for item in scenes:
        raw = _strip_xml_illegal(item.raw_content or "").strip()
        if not raw and not include_unwritten:
            continue
        unmarked = strip_story_marks(raw)
        raw_markers = tuple(scan_tk_markers(unmarked))
        total_tk += len(raw_markers)
        prose = strip_tk_markers(unmarked) if tk_mode == "strip" else unmarked
        paragraphs = _split_paragraphs(prose)
        if not paragraphs and not include_unwritten:
            continue
        plain_prose = "\n\n".join(paragraphs)
        markers = () if tk_mode == "strip" else tuple(scan_tk_markers(plain_prose))
        words = sum(len(p.split()) for p in paragraphs)
        compiled_scenes.append(
            CompiledScene(
                plan_id=item.plan_id,
                scene_number=item.scene_number,
                title=_strip_xml_illegal(item.title),
                arc_id=item.arc_id,
                arc_title=_strip_xml_illegal(item.arc_title) if item.arc_title else None,
                beat_id=item.beat_id,
                beat_title=_strip_xml_illegal(item.beat_title) if item.beat_title else None,
                pov_name=_strip_xml_illegal(item.pov_name) if item.pov_name else None,
                source_id=item.source_id,
                version_id=item.version_id,
                plain_prose=plain_prose,
                paragraphs=paragraphs,
                words=words,
                tk_markers=markers,
            )
        )

    if tk_mode == "refuse_if_present" and total_tk > 0:
        raise TkPresentError(
            f"Cannot export yet: {total_tk} unfinished [TK] placeholder(s) remain in the manuscript. "
            "Resolve them in the Edit inbox or choose Keep/Strip placeholders."
        )

    has_beats = any(s.beat_id for s in compiled_scenes)
    has_arcs = any(s.arc_id for s in compiled_scenes)
    effective_grouping: ChapterGrouping = grouping
    if grouping == "beats_as_chapters" and not has_beats:
        effective_grouping = "scenes_as_chapters"
    elif grouping == "arcs_as_chapters" and not has_arcs:
        effective_grouping = "scenes_as_chapters"

    grouped: list[tuple[str, str | None, list[CompiledScene]]] = []
    current_key: str | None = None
    for sc in compiled_scenes:
        if effective_grouping == "beats_as_chapters":
            key = f"beat:{sc.beat_id}" if sc.beat_id else f"scene:{sc.plan_id}"
            title = sc.beat_title or sc.title
            part_title = sc.arc_title
        elif effective_grouping == "arcs_as_chapters":
            key = f"arc:{sc.arc_id}" if sc.arc_id else f"scene:{sc.plan_id}"
            title = sc.arc_title or sc.title
            part_title = None
        else:
            key = f"scene:{sc.plan_id}"
            title = sc.title
            part_title = sc.arc_title

        if grouped and key == current_key:
            grouped[-1][2].append(sc)
        else:
            grouped.append((title, part_title, [sc]))
            current_key = key

    chapters = tuple(
        CompiledChapter(
            number=idx,
            title=ch_title,
            part_title=part_title,
            scenes=tuple(ch_scenes),
            words=sum(s.words for s in ch_scenes),
        )
        for idx, (ch_title, part_title, ch_scenes) in enumerate(grouped, start=1)
    )

    written_count = sum(1 for s in compiled_scenes if s.words > 0)
    total_words = sum(c.words for c in chapters)
    clean_break = scene_break if scene_break in ("* * *", "#", "") else "* * *"

    return CompiledManuscript(
        front_matter=clean_fm,
        branch_id=branch_id,
        grouping=effective_grouping,
        scene_break=clean_break,
        chapters=chapters,
        total_scenes=len(scenes),
        written_scenes=written_count,
        total_words=total_words,
        tk_count=total_tk,
    )


def safe_export_filename(title: str, fmt: ExportFormat) -> str:
    """Return a clean ASCII filename safe for HTTP ``Content-Disposition`` headers."""
    slug = re.sub(r"[^A-Za-z0-9]+", "-", title.strip()).strip("-").lower()
    if not slug:
        slug = "manuscript"
    slug = slug[:64]
    suffix = "-manuscript" if fmt == "docx_manuscript" else ""
    return f"{slug}{suffix}.{FILE_EXTENSIONS[fmt]}"


# ------------------------------------------------------------------ Markdown


def export_markdown(manuscript: CompiledManuscript) -> bytes:
    """Render manuscript as clean Markdown with front matter, parts, chapters, and scene breaks."""
    fm = _clean_front_matter(manuscript.front_matter)
    lines: list[str] = [f"# {fm.title}"]
    if fm.subtitle:
        lines.append(f"*{fm.subtitle}*")
    if fm.author_name:
        lines.append(f"\nBy {fm.author_name}")
    if fm.epigraph:
        lines.append("\n> " + "\n> ".join(fm.epigraph.strip().splitlines()))
    lines.append("")

    last_part: str | None = None
    for ch in manuscript.chapters:
        if ch.part_title and ch.part_title != last_part:
            lines.append(f"## {ch.part_title}\n")
            last_part = ch.part_title
        lines.append(f"### Chapter {ch.number}: {ch.title}\n")
        for s_idx, sc in enumerate(ch.scenes):
            if s_idx > 0:
                if manuscript.scene_break:
                    lines.append(f"{manuscript.scene_break}\n")
                else:
                    lines.append("")
            for para in sc.paragraphs:
                lines.append(para)
                lines.append("")

    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


# ------------------------------------------------------------------ DOCX


def _surname(author_name: str) -> str:
    parts = [p for p in author_name.strip().split() if p]
    return parts[-1].upper() if parts else "AUTHOR"


def export_docx(
    manuscript: CompiledManuscript, *, preset: Literal["clean", "shunn"] = "clean"
) -> bytes:
    """Render manuscript as DOCX (clean reader edition or Shunn Standard Manuscript Format)."""
    from docx import Document
    from docx.enum.text import WD_ALIGN_PARAGRAPH
    from docx.shared import Inches, Pt

    doc = Document()
    fm = _clean_front_matter(manuscript.front_matter)
    is_shunn = preset == "shunn"

    for section in doc.sections:
        section.top_margin = Inches(1.0)
        section.bottom_margin = Inches(1.0)
        section.left_margin = Inches(1.0)
        section.right_margin = Inches(1.0)
        if is_shunn:
            section.different_first_page_header_footer = True
            header_para = section.header.paragraphs[0]
            header_para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
            short_title = fm.title.upper()[:36]
            h_run = header_para.add_run(f"{_surname(fm.author_name)} / {short_title}")
            h_run.font.name = "Times New Roman"
            h_run.font.size = Pt(12)

    normal_style = doc.styles["Normal"]
    normal_style.font.name = "Times New Roman" if is_shunn else "Georgia"
    normal_style.font.size = Pt(12 if is_shunn else 11)
    normal_style.paragraph_format.line_spacing = 2.0 if is_shunn else 1.4
    normal_style.paragraph_format.space_after = Pt(0 if is_shunn else 6)

    if is_shunn:
        rounded_words = int(round(manuscript.total_words / 100.0) * 100)
        wc_para = doc.add_paragraph(f"Approx. {rounded_words:,} words")
        wc_para.alignment = WD_ALIGN_PARAGRAPH.RIGHT
        for _ in range(6):
            doc.add_paragraph("")
    title_p = doc.add_paragraph()
    title_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
    t_run = title_p.add_run(fm.title.upper() if is_shunn else fm.title)
    t_run.bold = True
    t_run.font.size = Pt(14 if is_shunn else 22)

    if fm.subtitle:
        sub_p = doc.add_paragraph()
        sub_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        sub_run = sub_p.add_run(fm.subtitle)
        sub_run.italic = True
        sub_run.font.size = Pt(12 if is_shunn else 14)

    if fm.author_name:
        by_p = doc.add_paragraph()
        by_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        by_p.add_run(f"by {fm.author_name}")

    if fm.epigraph:
        epi_p = doc.add_paragraph()
        epi_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        epi_run = epi_p.add_run(fm.epigraph)
        epi_run.italic = True

    last_part: str | None = None
    break_symbol = "#" if is_shunn else manuscript.scene_break

    for ch in manuscript.chapters:
        doc.add_page_break()
        if ch.part_title and ch.part_title != last_part:
            part_p = doc.add_paragraph()
            part_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
            p_run = part_p.add_run(_strip_xml_illegal(ch.part_title).upper())
            p_run.bold = True
            p_run.font.size = Pt(12 if is_shunn else 14)
            last_part = ch.part_title

        ch_p = doc.add_paragraph()
        ch_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        ch_title_clean = _strip_xml_illegal(ch.title)
        ch_label = (
            f"CHAPTER {ch.number}\n{ch_title_clean}"
            if is_shunn
            else f"Chapter {ch.number}: {ch_title_clean}"
        )
        c_run = ch_p.add_run(ch_label)
        c_run.bold = True
        c_run.font.size = Pt(12 if is_shunn else 16)
        ch_p.paragraph_format.space_after = Pt(18)

        for s_idx, sc in enumerate(ch.scenes):
            if s_idx > 0:
                sb_p = doc.add_paragraph()
                sb_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
                if break_symbol:
                    sb_p.add_run(break_symbol)
            for p_idx, para in enumerate(sc.paragraphs):
                p = doc.add_paragraph(_strip_xml_illegal(para))
                if is_shunn:
                    p.paragraph_format.first_line_indent = Inches(0.5)
                    p.paragraph_format.line_spacing = 2.0
                elif p_idx > 0:
                    p.paragraph_format.first_line_indent = Inches(0.25)

    if is_shunn:
        end_p = doc.add_paragraph()
        end_p.alignment = WD_ALIGN_PARAGRAPH.CENTER
        end_p.add_run("###")

    buf = io.BytesIO()
    doc.save(buf)
    return buf.getvalue()


# ------------------------------------------------------------------ EPUB 3


def _xhtml_escape(text: str) -> str:
    return xml_utils.escape(_strip_xml_illegal(text), {'"': "&quot;", "'": "&#39;"})


def export_epub(manuscript: CompiledManuscript, *, book_seed: str = "") -> bytes:
    """Render a valid EPUB 3 archive (stdlib zipfile; uncompressed ``mimetype`` entry first)."""
    fm = _clean_front_matter(manuscript.front_matter)
    seed_bits = "|".join(
        [
            book_seed or "novel-engine",
            manuscript.branch_id or "main",
            fm.title,
            fm.author_name,
        ]
    )
    book_uuid = f"urn:uuid:{uuid.uuid5(uuid.NAMESPACE_URL, seed_bits)}"
    modified = datetime.now(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")

    css = (
        "body { font-family: Georgia, serif; line-height: 1.65; margin: 1.5em; }\n"
        "h1, h2 { text-align: center; font-weight: 600; }\n"
        ".part { text-transform: uppercase; letter-spacing: 0.12em; font-size: 0.9em; color: #555; }\n"
        "p { margin: 0 0 0.75em 0; text-indent: 1.2em; }\n"
        "p.first { text-indent: 0; }\n"
        ".scenebreak { text-align: center; text-indent: 0; margin: 1.25em 0; letter-spacing: 0.3em; }\n"
        ".titlepage { text-align: center; margin-top: 25%; }\n"
        ".epigraph { font-style: italic; margin: 2em auto; max-width: 28em; text-align: center; }\n"
    )

    container_xml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">\n'
        "  <rootfiles>\n"
        '    <rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/>\n'
        "  </rootfiles>\n"
        "</container>\n"
    )

    title_body = [f'<div class="titlepage"><h1>{_xhtml_escape(fm.title)}</h1>']
    if fm.subtitle:
        title_body.append(f'<p class="first"><em>{_xhtml_escape(fm.subtitle)}</em></p>')
    if fm.author_name:
        title_body.append(f'<p class="first">{_xhtml_escape(fm.author_name)}</p>')
    if fm.epigraph:
        ep_lines = "<br/>".join(_xhtml_escape(ln) for ln in fm.epigraph.splitlines())
        title_body.append(
            f'<blockquote class="epigraph"><p class="first">{ep_lines}</p></blockquote>'
        )
    title_body.append("</div>")

    title_xhtml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en">\n'
        f"<head><title>{_xhtml_escape(fm.title)}</title>"
        '<link rel="stylesheet" type="text/css" href="styles.css"/></head>\n'
        f"<body>{''.join(title_body)}</body>\n"
        "</html>\n"
    )

    chapter_files: list[tuple[str, str, str]] = []
    last_part: str | None = None
    for ch in manuscript.chapters:
        fname = f"chapter_{ch.number:03d}.xhtml"
        item_id = f"ch{ch.number:03d}"
        parts_html: list[str] = []
        if ch.part_title and ch.part_title != last_part:
            parts_html.append(f'<p class="part">{_xhtml_escape(ch.part_title)}</p>')
            last_part = ch.part_title
        parts_html.append(f"<h2>Chapter {ch.number}: {_xhtml_escape(ch.title)}</h2>")
        for s_idx, sc in enumerate(ch.scenes):
            if s_idx > 0:
                sym = _xhtml_escape(manuscript.scene_break or " ")
                parts_html.append(f'<p class="scenebreak">{sym}</p>')
            for p_idx, para in enumerate(sc.paragraphs):
                cls = ' class="first"' if p_idx == 0 else ""
                parts_html.append(f"<p{cls}>{_xhtml_escape(para)}</p>")
        xhtml = (
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            "<!DOCTYPE html>\n"
            '<html xmlns="http://www.w3.org/1999/xhtml" xml:lang="en">\n'
            f"<head><title>Chapter {ch.number}: {_xhtml_escape(ch.title)}</title>"
            '<link rel="stylesheet" type="text/css" href="styles.css"/></head>\n'
            f"<body>{''.join(parts_html)}</body>\n"
            "</html>\n"
        )
        chapter_files.append((item_id, fname, xhtml))

    nav_items = [
        f'      <li><a href="{fname}">Chapter {ch.number}: {_xhtml_escape(ch.title)}</a></li>'
        for ch, (_, fname, _) in zip(manuscript.chapters, chapter_files, strict=True)
    ]
    nav_xhtml = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        "<!DOCTYPE html>\n"
        '<html xmlns="http://www.w3.org/1999/xhtml" xmlns:epub="http://www.idpf.org/2007/ops" xml:lang="en">\n'
        f"<head><title>{_xhtml_escape(fm.title)}</title></head>\n"
        "<body>\n"
        '  <nav epub:type="toc" id="toc">\n'
        "    <h1>Table of Contents</h1>\n"
        "    <ol>\n"
        '      <li><a href="titlepage.xhtml">Title Page</a></li>\n'
        + "\n".join(nav_items)
        + "\n    </ol>\n"
        "  </nav>\n"
        "</body>\n"
        "</html>\n"
    )

    manifest_items = [
        '    <item id="nav" href="nav.xhtml" media-type="application/xhtml+xml" properties="nav"/>',
        '    <item id="css" href="styles.css" media-type="text/css"/>',
        '    <item id="titlepage" href="titlepage.xhtml" media-type="application/xhtml+xml"/>',
    ]
    spine_items = ['    <itemref idref="titlepage"/>']
    for item_id, fname, _ in chapter_files:
        manifest_items.append(
            f'    <item id="{item_id}" href="{fname}" media-type="application/xhtml+xml"/>'
        )
        spine_items.append(f'    <itemref idref="{item_id}"/>')

    author_dc = (
        f"    <dc:creator>{_xhtml_escape(fm.author_name)}</dc:creator>\n" if fm.author_name else ""
    )
    content_opf = (
        '<?xml version="1.0" encoding="UTF-8"?>\n'
        '<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="pub-id">\n'
        '  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">\n'
        f'    <dc:identifier id="pub-id">{book_uuid}</dc:identifier>\n'
        f"    <dc:title>{_xhtml_escape(fm.title)}</dc:title>\n"
        f"{author_dc}"
        "    <dc:language>en</dc:language>\n"
        f'    <meta property="dcterms:modified">{modified}</meta>\n'
        "  </metadata>\n"
        "  <manifest>\n" + "\n".join(manifest_items) + "\n  </manifest>\n"
        "  <spine>\n" + "\n".join(spine_items) + "\n  </spine>\n"
        "</package>\n"
    )

    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_STORED)
        zf.writestr("META-INF/container.xml", container_xml.encode("utf-8"), zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", content_opf.encode("utf-8"), zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/nav.xhtml", nav_xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/styles.css", css.encode("utf-8"), zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/titlepage.xhtml", title_xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED)
        for _, fname, xhtml in chapter_files:
            zf.writestr(f"OEBPS/{fname}", xhtml.encode("utf-8"), zipfile.ZIP_DEFLATED)
    return buf.getvalue()


# ------------------------------------------------------------------ LaTeX


_LATEX_ESCAPES: dict[str, str] = {
    "\\": r"\textbackslash{}",
    "{": r"\{",
    "}": r"\}",
    "$": r"\$",
    "%": r"\%",
    "&": r"\&",
    "#": r"\#",
    "_": r"\_",
    "~": r"\textasciitilde{}",
    "^": r"\textasciicircum{}",
}
_LATEX_RE = re.compile(r"([\\{}$%&#_~^])")


def escape_latex(text: str) -> str:
    """Escape all 10 LaTeX special characters, strip control chars, and normalize typography."""
    cleaned = _strip_xml_illegal(text)
    escaped = _LATEX_RE.sub(lambda m: _LATEX_ESCAPES[m.group(1)], cleaned)
    escaped = escaped.replace("—", "---").replace("–", "--")
    escaped = escaped.replace("…", r"\ldots{}")
    escaped = escaped.replace("\u00a0", "~")
    escaped = escaped.replace("«", "<<").replace("»", ">>")
    escaped = escaped.replace("“", "``").replace("”", "''")
    escaped = escaped.replace("‘", "`").replace("’", "'")
    return escaped


def _escape_latex_inline(text: str) -> str:
    """Single-line LaTeX escape for macro arguments like ``\\title`` and ``\\chapter``."""
    return escape_latex(" ".join(text.split()))


def export_latex(
    manuscript: CompiledManuscript, *, document_class: LatexDocClass = "book"
) -> bytes:
    """Render manuscript as a clean typesetting-ready LaTeX ``.tex`` source."""
    doc_cls = document_class if document_class in ("book", "memoir") else "book"
    fm = _clean_front_matter(manuscript.front_matter)
    sb_symbol = _escape_latex_inline(manuscript.scene_break) if manuscript.scene_break else ""
    sb_macro = (
        rf"\newcommand{{\scenebreak}}{{\par\bigskip\begin{{center}}{sb_symbol}\end{{center}}\bigskip\noindent}}"
        if sb_symbol
        else r"\newcommand{\scenebreak}{\par\bigskip\noindent}"
    )

    lines: list[str] = [
        rf"\documentclass[11pt,openany]{{{doc_cls}}}",
        r"\usepackage[utf8]{inputenc}",
        r"\usepackage[T1]{fontenc}",
        r"\usepackage{lmodern}",
    ]
    if doc_cls == "book":
        lines.append(r"\usepackage[margin=1in]{geometry}")
    lines.extend(
        [
            r"\usepackage{microtype}",
            sb_macro,
            "",
            rf"\title{{{_escape_latex_inline(fm.title)}"
            + (rf" \\ \large {_escape_latex_inline(fm.subtitle)}" if fm.subtitle else "")
            + "}",
            rf"\author{{{_escape_latex_inline(fm.author_name)}}}",
            r"\date{}",
            "",
            r"\begin{document}",
            r"\frontmatter",
            r"\maketitle",
        ]
    )
    if fm.epigraph:
        lines.extend(
            [
                r"\begin{quote}\itshape",
                escape_latex(fm.epigraph),
                r"\end{quote}",
            ]
        )
    lines.extend([r"\tableofcontents", r"\mainmatter", ""])

    last_part: str | None = None
    for ch in manuscript.chapters:
        if ch.part_title and ch.part_title != last_part:
            lines.append(rf"\part{{{_escape_latex_inline(ch.part_title)}}}")
            lines.append("")
            last_part = ch.part_title
        lines.append(rf"\chapter{{{_escape_latex_inline(ch.title)}}}")
        lines.append("")
        for s_idx, sc in enumerate(ch.scenes):
            if s_idx > 0:
                lines.append(r"\scenebreak")
                lines.append("")
            for para in sc.paragraphs:
                lines.append(escape_latex(para))
                lines.append("")

    lines.append(r"\end{document}")
    return ("\n".join(lines).rstrip() + "\n").encode("utf-8")


__all__ = [
    "FILE_EXTENSIONS",
    "MIME_TYPES",
    "ChapterGrouping",
    "CompiledChapter",
    "CompiledManuscript",
    "CompiledScene",
    "ExportFormat",
    "FrontMatter",
    "LatexDocClass",
    "ManuscriptSceneInput",
    "TkExportMode",
    "TkPresentError",
    "compile_manuscript",
    "escape_latex",
    "export_docx",
    "export_epub",
    "export_latex",
    "export_markdown",
    "safe_export_filename",
]
