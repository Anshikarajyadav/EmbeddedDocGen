import json
import logging
import re
import textwrap
from datetime import datetime
from pathlib import Path

import markdown
from weasyprint import HTML as WP_HTML

from modules.mermaid_renderer import PLACEHOLDER_MARKER

logger = logging.getLogger(__name__)

def _remove_empty_sections(md_text: str) -> str:
    md_text = re.sub(
        r'(#{1,4}[^\n]+\n+)No evidence found in source\.?[ \t]*\n(?=#{1,4}|\Z)',
        '',
        md_text,
        flags=re.IGNORECASE | re.MULTILINE,
    )
    md_text = re.sub(
        r'^No evidence found in source\.?[ \t]*$', '',
        md_text, flags=re.MULTILINE | re.IGNORECASE,
    )
    md_text = re.sub(r'\n{3,}', '\n\n', md_text)
    return md_text

def _md_to_html(md_text: str) -> str:
    md_text = re.sub(r'\$O\(([^)]+)\)\$', r'O(\1)', md_text)
    md_text = re.sub(r'\$([^$]+)\$', r'\1', md_text)
    md_text = re.sub(r'```mermaid\n.*?```', '', md_text, flags=re.DOTALL)
    md_text = _remove_empty_sections(md_text)
    # "toc" isn't rendered as a visible block here (no [TOC] token in the
    # source) — we only use it so python-markdown stamps a stable, unique
    # id="..." on every heading, which the new Table of Contents page links to.
    extensions = ["fenced_code", "tables", "nl2br", "attr_list", "def_list", "toc"]
    md = markdown.Markdown(
        extensions=extensions,
        extension_configs={"toc": {"anchorlink": False, "permalink": False}},
    )
    return md.convert(md_text)

def _fix_svg_colors(svg_content: str) -> str:
    # IMPORTANT: this font-family MUST exactly match the "fontFamily" set in
    # mermaid_renderer.MERMAID_CONFIG["themeVariables"]. mmdc/Mermaid sizes
    # every box/label using ITS configured font at render time; if we then
    # force a *different* font here for the final PDF, glyph widths won't
    # match what the boxes were sized for, and text will spill past the box
    # border (this was the cause of "_PHASE"/labels getting sliced by their
    # own box outline — box sized for one font, rendered in another).
    style = (
        "<style>"
        "text, tspan { fill: #1e293b !important; font-family: Arial, Helvetica, sans-serif !important; }"
        ".node rect, .node circle, .node ellipse, .node polygon, .node path "
        "{ fill: #dbeafe !important; stroke: #1d4ed8 !important; stroke-width: 2px !important; }"
        ".label { fill: #1e293b !important; color: #1e293b !important; }"
        ".nodeLabel { fill: #1e293b !important; color: #1e293b !important; }"
        ".edgePath path { stroke: #334155 !important; stroke-width: 2px !important; }"
        "marker path { fill: #334155 !important; }"
        ".edgeLabel { background-color: #f8fafc !important; color: #1e293b !important; }"
        ".stateGroup rect { fill: #dbeafe !important; stroke: #1d4ed8 !important; }"
        ".stateLabel text { fill: #1e293b !important; }"
        ".transition { stroke: #334155 !important; }"
        ".start-state { fill: #1d4ed8 !important; }"
        ".end-state-outer { fill: #1d4ed8 !important; }"
        ".end-state-inner { fill: #ffffff !important; }"
        ".cluster rect { fill: #eff6ff !important; stroke: #1d4ed8 !important; }"
        "</style>"
    )
    svg_content = re.sub(r'<\?xml[^>]*\?>', '', svg_content).strip()
    svg_content = re.sub(r'(<svg[^>]*>)', r'\1' + style, svg_content, count=1)
    return svg_content

DIAGRAM_LABELS = {
    "workflow":      "System Workflow / Object Lifecycle",
    "callgraph":     "Function Call Graph",
    "dependency":    "Module Dependency Map",
    "state_machine": "State Machine Diagram",
}

DIAGRAM_HEADING_KEYWORDS = {
    "workflow":      ["primary object lifecycle", "object lifecycle", "primary object"],
    "state_machine": ["state machine analysis", "state machine"],
    "callgraph":     ["function call graph", "call graph"],
    "dependency":    ["module dependency graph", "module dependency", "dependency graph"],
}

HTML_TEMPLATE = """\
<!DOCTYPE html>
<html lang="en">
<head>
<meta charset="UTF-8"/>
<title>{{ project_name }} — BSW Documentation</title>
<style>
*, *::before, *::after { box-sizing: border-box; margin: 0; padding: 0; }

@page {
    size: A4;
    margin: 20mm 18mm 22mm 18mm;
    @bottom-center {
        content: "{{ project_name }} · AI-Aided BSW Documentation · Page " counter(page) " of " counter(pages);
        font-family: 'Courier New', monospace;
        font-size: 7.5pt;
        color: #64748b;
    }
    @top-right {
        content: "{{ generated_date }}";
        font-size: 7pt;
        color: #94a3b8;
        font-family: 'Courier New', monospace;
    }
}

body {
    font-family: 'Georgia', 'Times New Roman', serif;
    font-size: 10.5pt;
    line-height: 1.7;
    color: #1e293b;
    background: #ffffff;
}

/* ---- Cover page ---- */
.cover-page {
    height: 250mm;
    display: flex;
    flex-direction: column;
    justify-content: center;
    align-items: center;
    text-align: center;
    page-break-after: always;
}
.cover-eyebrow {
    font-family: 'Courier New', monospace; font-size: 10pt; font-weight: 700;
    letter-spacing: 3px; text-transform: uppercase; color: #0ea5e9; margin-bottom: 8mm;
}
.cover-title { font-family: 'Georgia', serif; font-size: 30pt; font-weight: 700; color: #0f172a; max-width: 150mm; margin-bottom: 5mm; }
.cover-subtitle { font-size: 13pt; color: #334155; margin-bottom: 22mm; }
.cover-meta { font-family: 'Courier New', monospace; font-size: 9pt; color: #64748b; line-height: 2.1; border-top: 1px solid #e2e8f0; padding-top: 6mm; }
.cover-meta strong { color: #334155; }

/* ---- Table of contents page ---- */
.toc-page { page-break-after: always; padding-top: 6mm; }
.toc-page-title { font-family: 'Courier New', monospace; font-size: 16pt; font-weight: 700; color: #0f172a; border-bottom: 2px solid #0ea5e9; padding-bottom: 3mm; margin-bottom: 9mm; }
.toc-list { list-style: none; }
.toc-list li { margin-bottom: 2.5mm; }
.toc-list a { text-decoration: none; color: #1e293b; display: flex; align-items: baseline; }
.toc-list a::after { content: target-counter(attr(href), page); color: #64748b; font-family: 'Courier New', monospace; font-size: 8.5pt; margin-left: auto; padding-left: 4mm; }
.toc-lvl1 a { font-weight: 700; font-size: 11.5pt; color: #0f172a; margin-top: 4mm; }
.toc-lvl2 a { font-size: 10.5pt; color: #1d4ed8; padding-left: 6mm; }
.toc-lvl3 a { font-size: 9.5pt; color: #374151; padding-left: 12mm; }

h1 { font-size: 18pt; color: #0f172a; margin: 8mm 0 3mm; padding-bottom: 2mm; border-bottom: 2px solid #0ea5e9; page-break-after: avoid; }
h2 { font-size: 14pt; color: #0f172a; margin: 7mm 0 3mm; page-break-after: avoid; }
h3 { font-size: 11pt; color: #1d4ed8; margin: 5mm 0 2mm; page-break-after: avoid; }
h4 { font-size: 10pt; color: #374151; margin: 4mm 0 1.5mm; page-break-after: avoid; }

p  { margin: 0 0 3mm; orphans: 3; widows: 3; overflow-wrap: break-word; }
ul, ol { padding-left: 7mm; margin: 0 0 3mm; }
li { margin-bottom: 1.5mm; }

table { width: 100%; border-collapse: collapse; margin: 4mm 0; font-size: 9pt; table-layout: fixed; word-wrap: break-word; }
thead { background: #0f172a; color: #f1f5f9; }
thead th { padding: 2.5mm 3mm; text-align: left; font-family: 'Courier New', monospace; font-size: 7.5pt; }
tbody tr:nth-child(even) { background: #f8fafc; }
tbody tr:nth-child(odd)  { background: #ffffff; }
tbody td { padding: 2mm 3mm; border-bottom: 0.5px solid #e2e8f0; border-right: 0.5px solid #e2e8f0; vertical-align: top; }
tr { page-break-inside: avoid; }

pre { background: #0f172a; color: #e2e8f0; padding: 3mm 4mm; border-radius: 2mm; font-family: 'Courier New', monospace; font-size: 7.5pt; line-height: 1.6; white-space: pre-wrap; word-break: break-all; margin: 3mm 0; page-break-inside: avoid; border-left: 3px solid #0ea5e9; }
code { font-family: 'Courier New', monospace; font-size: 8pt; background: #f1f5f9; color: #0369a1; padding: 0.5mm 1.5mm; border-radius: 1mm; }
pre code { background: transparent; color: inherit; padding: 0; }

.diagram-block { margin: 5mm 0 7mm; page-break-inside: avoid; }
.diagram-label { font-size: 10.5pt; font-weight: 700; color: #1d4ed8; margin-bottom: 2mm; padding: 2mm 3mm; background: #eff6ff; border-left: 4px solid #1d4ed8; border-radius: 0 2mm 2mm 0; }
.diagram-wrapper { background: #ffffff; border: 1px solid #cbd5e1; border-radius: 2mm; padding: 3mm; text-align: center; overflow: hidden; }
.diagram-wrapper svg { width: 100%; height: auto; display: block; margin: 0 auto; max-height: 160mm; }

blockquote { border-left: 4px solid #0ea5e9; background: #f0f9ff; padding: 3mm 5mm; margin: 3mm 0; border-radius: 0 2mm 2mm 0; color: #1e40af; }
hr { border: none; border-top: 1px solid #e2e8f0; margin: 5mm 0; }
.keep-together { page-break-inside: avoid; }
</style>
</head>
<body>

<div class="cover-page">
    <div class="cover-eyebrow">Architecture &amp; Design Review</div>
    <div class="cover-title">{{ project_name }}</div>
    <div class="cover-subtitle">AI-Aided BSW Documentation</div>
    <div class="cover-meta">
        <strong>Generated:</strong> {{ generated_date }}<br/>
        <strong>Depth:</strong> {{ analysis_depth }}<br/>
        <strong>Language:</strong> {{ language }}<br/>
        <strong>Files Analysed:</strong> {{ file_count }}<br/>
        <strong>Generator:</strong> EmbeddedDocGen · Gemini Enterprise · Vertex AI
    </div>
</div>

{{ toc_page_html }}

<div class="doc-body">
{{ doc_html_with_diagrams }}
</div>

</body>
</html>
"""

def _make_diagram_html(label: str, svg_content: str) -> str:
    return (
        f'\n<div class="diagram-block keep-together">'
        f'<div class="diagram-label">{label}</div>'
        f'<div class="diagram-wrapper">{svg_content}</div>'
        f'</div>\n'
    )

def _inject_diagrams_inline(doc_html: str, svg_paths: dict) -> str:
    diagram_svgs = {}
    for name in DIAGRAM_LABELS:
        p = svg_paths.get(name) if svg_paths else None
        if not p or not Path(p).exists():
            logger.warning("SVG missing for '%s'", name)
            continue
        try:
            raw = Path(p).read_text(encoding="utf-8")
            if PLACEHOLDER_MARKER in raw:
                logger.info("Skipping '%s' — placeholder SVG (no source data).", name)
                continue
            diagram_svgs[name] = _fix_svg_colors(raw)
            logger.info("Loaded SVG for '%s' (%d bytes)", name, len(raw))
        except Exception as exc:
            logger.error("Could not read SVG for '%s': %s", name, exc)

    if not diagram_svgs:
        logger.info("No real diagrams to inject.")
        return doc_html

    heading_pattern = re.compile(
        r'(<h[1-3][^>]*>)(.*?)(</h[1-3]>)', re.IGNORECASE | re.DOTALL
    )
    all_headings = [
        re.sub(r'<[^>]+>', '', m.group(2)).strip()
        for m in heading_pattern.finditer(doc_html)
    ]
    logger.info("Headings found in HTML: %s", all_headings)

    for name, label in DIAGRAM_LABELS.items():
        svg_content = diagram_svgs.get(name)
        if not svg_content:
            continue
        diagram_html = _make_diagram_html(label, svg_content)
        keywords = DIAGRAM_HEADING_KEYWORDS.get(name, [])
        injected = False
        for m in heading_pattern.finditer(doc_html):
            heading_text_clean = re.sub(r'<[^>]+>', '', m.group(2)).lower()
            if any(kw.lower() in heading_text_clean for kw in keywords):
                insert_pos = m.end()
                doc_html = doc_html[:insert_pos] + diagram_html + doc_html[insert_pos:]
                logger.info(
                    "Injected '%s' after heading: '%s'", name, heading_text_clean.strip()
                )
                injected = True
                break
        if not injected:
            logger.warning(
                "No h2 heading matched for '%s' — appending at end.", name
            )
            doc_html += diagram_html

    return doc_html

def _build_toc_page_html(doc_html: str) -> str:
    """Pull every h1/h2/h3 (with the id= stamped by the 'toc' markdown
    extension) out of the rendered doc body and turn them into a page of
    clickable links. WeasyPrint resolves target-counter(attr(href), page)
    to the real printed page number, so entries behave like a normal
    Word/PDF table of contents."""
    pattern = re.compile(r'<h([1-3])[^>]*\sid="([^"]+)"[^>]*>(.*?)</h\1>', re.DOTALL)
    entries = []
    for m in pattern.finditer(doc_html):
        level = int(m.group(1))
        anchor = m.group(2)
        text = re.sub(r'<[^>]+>', '', m.group(3)).strip()
        if text:
            entries.append((level, anchor, text))

    if not entries:
        return ""

    items = "".join(
        f'<li class="toc-lvl{level}"><a href="#{anchor}">{text}</a></li>'
        for level, anchor, text in entries
    )
    return (
        '<div class="toc-page">'
        '<div class="toc-page-title">Table of Contents</div>'
        f'<ul class="toc-list">{items}</ul>'
        '</div>'
    )

def build_html_report(
    project_name: str,
    analysis_depth: str,
    doc_markdown: str,
    svg_paths: dict,
    arch_json: dict,
) -> str:
    logger.info("Building HTML report...")
    doc_html = _md_to_html(doc_markdown)
    doc_html_with_diagrams = _inject_diagrams_inline(doc_html, svg_paths)
    toc_page_html = _build_toc_page_html(doc_html_with_diagrams)

    from jinja2 import Template
    html = Template(HTML_TEMPLATE).render(
        project_name=project_name,
        generated_date=datetime.now().strftime("%d %B %Y · %H:%M"),
        analysis_depth=analysis_depth,
        language=arch_json.get("language", "C/C++"),
        file_count=len(arch_json.get("files", [])),
        toc_page_html=toc_page_html,
        doc_html_with_diagrams=doc_html_with_diagrams,
    )
    logger.info("HTML report built (%d chars).", len(html))
    return html

def html_to_pdf(html_content: str, output_path: Path) -> Path:
    logger.info("Converting HTML → PDF...")
    output_path = Path(output_path)
    output_path.parent.mkdir(parents=True, exist_ok=True)
    WP_HTML(string=html_content).write_pdf(str(output_path))
    size_kb = output_path.stat().st_size // 1024
    logger.info("PDF written: %s (%d KB)", output_path, size_kb)
    return output_path

def _diagram_keyword_match(heading_text: str, already_injected: set):
    heading_lower = heading_text.lower()
    for name, keywords in DIAGRAM_HEADING_KEYWORDS.items():
        if name in already_injected:
            continue
        if any(kw.lower() in heading_lower for kw in keywords):
            return name
    return None

def _fit_image_size(image_path, max_width_in=6.5, max_height_in=8.5):
    from docx.shared import Inches
    from docx.image.image import Image as DocxImage

    img = DocxImage.from_file(str(image_path))
    dpi_w = img.horz_dpi or 96
    dpi_h = img.vert_dpi or 96
    native_w_in = img.px_width / dpi_w
    native_h_in = img.px_height / dpi_h
    scale = min(max_width_in / native_w_in, max_height_in / native_h_in)
    return Inches(native_w_in * scale), Inches(native_h_in * scale)

def _insert_diagram_into_docx(doc, name: str, image_path) -> None:
    from docx.shared import Pt, RGBColor

    label = DIAGRAM_LABELS.get(name, name)
    label_para = doc.add_paragraph()
    run = label_para.add_run(label)
    run.bold = True
    run.font.size = Pt(10.5)
    run.font.color.rgb = RGBColor(0x1d, 0x4e, 0xd8)
    try:
        w, h = _fit_image_size(image_path)
        doc.add_picture(str(image_path), width=w, height=h)
    except Exception as exc:
        logger.warning("Could not embed diagram image '%s' in DOCX: %s", name, exc)
    doc.add_paragraph()

def _insert_toc_field(doc) -> None:
    """Insert a native Word 'Table of Contents' field (Insert > Table of
    Contents equivalent). It reads whatever Heading 1-3 paragraphs exist in
    the document, so it always matches the real content and page numbers,
    and entries are clickable once Word renders/updates the field."""
    from docx.oxml.ns import qn
    from docx.oxml import OxmlElement

    paragraph = doc.add_paragraph()
    run = paragraph.add_run()
    r = run._r

    fld_begin = OxmlElement("w:fldChar")
    fld_begin.set(qn("w:fldCharType"), "begin")

    instr = OxmlElement("w:instrText")
    instr.set(qn("xml:space"), "preserve")
    instr.text = 'TOC \\o "1-3" \\h \\z \\u'

    fld_separate = OxmlElement("w:fldChar")
    fld_separate.set(qn("w:fldCharType"), "separate")

    placeholder = OxmlElement("w:t")
    placeholder.text = "Right-click here and choose \u201cUpdate Field\u201d to generate the table of contents."

    fld_end = OxmlElement("w:fldChar")
    fld_end.set(qn("w:fldCharType"), "end")

    for el in (fld_begin, instr, fld_separate, placeholder, fld_end):
        r.append(el)

def build_docx(
    project_name: str,
    doc_markdown: str,
    arch_json: dict,
    analysis_depth: str = "Architecture Review",
    png_paths: dict = None,
) -> bytes:
    try:
        from docx import Document
        from docx.shared import Pt, RGBColor, Inches
        from docx.enum.text import WD_ALIGN_PARAGRAPH
        from docx.oxml.ns import qn
        from docx.oxml import OxmlElement
        import re as _re
    except ImportError:
        logger.error("python-docx not installed — returning empty bytes. pip install python-docx")
        return b""

    png_paths = png_paths or {}
    injected_diagrams = set()

    doc = Document()

    for section in doc.sections:
        section.top_margin    = Inches(1.0)
        section.bottom_margin = Inches(1.0)
        section.left_margin   = Inches(1.0)
        section.right_margin  = Inches(1.0)

    style = doc.styles["Normal"]
    style.font.name = "Arial"
    style.font.size = Pt(10.5)

    def _set_heading_color(para, hex_color: str):
        r, g, b = (int(hex_color[i:i+2], 16) for i in (0, 2, 4))
        for run in para.runs:
            run.font.color.rgb = RGBColor(r, g, b)

    # ---- Cover page ----
    for _ in range(6):
        doc.add_paragraph()

    eyebrow = doc.add_paragraph()
    eyebrow.alignment = WD_ALIGN_PARAGRAPH.CENTER
    er = eyebrow.add_run("ARCHITECTURE & DESIGN REVIEW")
    er.bold = True
    er.font.size = Pt(10)
    er.font.color.rgb = RGBColor(0x0e, 0xa5, 0xe9)

    cover_title = doc.add_paragraph()
    cover_title.alignment = WD_ALIGN_PARAGRAPH.CENTER
    ctr = cover_title.add_run(project_name)
    ctr.bold = True
    ctr.font.size = Pt(30)
    ctr.font.color.rgb = RGBColor(0x0f, 0x17, 0x2a)

    subtitle = doc.add_paragraph()
    subtitle.alignment = WD_ALIGN_PARAGRAPH.CENTER
    sr = subtitle.add_run("AI-Aided BSW Documentation")
    sr.font.size = Pt(13)
    sr.font.color.rgb = RGBColor(0x33, 0x41, 0x55)

    for _ in range(4):
        doc.add_paragraph()

    meta_lines = [
        f"Generated: {datetime.now().strftime('%d %B %Y · %H:%M')}",
        f"Depth: {analysis_depth}",
        f"Language: {arch_json.get('language', 'C/C++')}",
        f"Files Analysed: {len(arch_json.get('files', []))}",
        "Generator: EmbeddedDocGen · Gemini Enterprise · Vertex AI",
    ]
    meta_para = doc.add_paragraph()
    meta_para.alignment = WD_ALIGN_PARAGRAPH.CENTER
    for idx, meta_line in enumerate(meta_lines):
        mr = meta_para.add_run(meta_line)
        mr.font.size = Pt(9)
        mr.font.color.rgb = RGBColor(0x64, 0x74, 0x8B)
        if idx < len(meta_lines) - 1:
            meta_para.add_run().add_break()

    doc.add_page_break()

    # ---- Table of contents page ----
    toc_heading = doc.add_heading("Table of Contents", level=1)
    _set_heading_color(toc_heading, "0f172a")
    toc_hint = doc.add_paragraph()
    hint_run = toc_hint.add_run(
        "(Right-click below and choose \u201cUpdate Field\u201d to populate page numbers)"
    )
    hint_run.italic = True
    hint_run.font.size = Pt(8.5)
    hint_run.font.color.rgb = RGBColor(0x94, 0xa3, 0xb8)
    _insert_toc_field(doc)
    doc.add_page_break()

    md_clean = _re.sub(r'```mermaid\n.*?```', '', doc_markdown, flags=_re.DOTALL)
    md_clean = _re.sub(r'\$O\(([^)]+)\)\$', r'O(\1)', md_clean)
    md_clean = _re.sub(r'\$([^$]+)\$', r'\1', md_clean)
    md_clean = _remove_empty_sections(md_clean)

    lines = md_clean.split("\n")
    i = 0
    while i < len(lines):
        line = lines[i]

        heading_match = _re.match(r'^(#{1,4})\s+(.*)', line)
        if heading_match:
            level = len(heading_match.group(1))
            text  = heading_match.group(2).strip()
            para  = doc.add_heading(text, level=min(level, 4))
            colors = {1: "0f172a", 2: "0f172a", 3: "1d4ed8", 4: "374151"}
            _set_heading_color(para, colors.get(level, "0f172a"))

            matched_name = _diagram_keyword_match(text, injected_diagrams)
            if matched_name is not None:
                img_path = png_paths.get(matched_name)
                if img_path and Path(img_path).exists():
                    _insert_diagram_into_docx(doc, matched_name, img_path)
                injected_diagrams.add(matched_name)

            i += 1
            continue

        if line.startswith("|") and i + 1 < len(lines) and lines[i + 1].startswith("|---"):
            header_cells = [c.strip() for c in line.strip("|").split("|")]
            i += 2
            rows_data: list = []
            while i < len(lines) and lines[i].startswith("|"):
                row_cells = [c.strip() for c in lines[i].strip("|").split("|")]
                rows_data.append(row_cells)
                i += 1

            ncols = max(len(header_cells), max((len(r) for r in rows_data), default=1))
            table = doc.add_table(rows=1 + len(rows_data), cols=ncols)
            table.style = "Table Grid"

            hdr_row = table.rows[0]
            for col_idx, cell_text in enumerate(header_cells):
                cell = hdr_row.cells[col_idx]
                cell.text = cell_text
                for run in cell.paragraphs[0].runs:
                    run.font.bold = True
                    run.font.color.rgb = RGBColor(0xFF, 0xFF, 0xFF)
                tc = cell._tc
                tcPr = tc.get_or_add_tcPr()
                shd = OxmlElement("w:shd")
                shd.set(qn("w:val"), "clear")
                shd.set(qn("w:color"), "auto")
                shd.set(qn("w:fill"), "0F172A")
                tcPr.append(shd)

            for row_idx, row_data in enumerate(rows_data):
                docx_row = table.rows[row_idx + 1]
                fill_color = "F8FAFC" if row_idx % 2 == 0 else "FFFFFF"
                for col_idx in range(ncols):
                    cell_text = row_data[col_idx] if col_idx < len(row_data) else ""
                    cell = docx_row.cells[col_idx]
                    cell.text = cell_text
                    tc = cell._tc
                    tcPr = tc.get_or_add_tcPr()
                    shd = OxmlElement("w:shd")
                    shd.set(qn("w:val"), "clear")
                    shd.set(qn("w:color"), "auto")
                    shd.set(qn("w:fill"), fill_color)
                    tcPr.append(shd)

            doc.add_paragraph()
            continue

        if line.startswith("```"):
            i += 1
            code_lines: list = []
            while i < len(lines) and not lines[i].startswith("```"):
                code_lines.append(lines[i])
                i += 1
            i += 1
            code_para = doc.add_paragraph("\n".join(code_lines))
            code_para.style = "No Spacing"
            for run in code_para.runs:
                run.font.name = "Courier New"
                run.font.size = Pt(8)
            pPr = code_para._p.get_or_add_pPr()
            shd = OxmlElement("w:shd")
            shd.set(qn("w:val"), "clear")
            shd.set(qn("w:color"), "auto")
            shd.set(qn("w:fill"), "0F172A")
            pPr.append(shd)
            for run in code_para.runs:
                run.font.color.rgb = RGBColor(0xE2, 0xE8, 0xF0)
            continue

        ul_match = _re.match(r'^(\s*)[-*]\s+(.*)', line)
        ol_match = _re.match(r'^(\s*)\d+\.\s+(.*)', line)
        if ul_match:
            para = doc.add_paragraph(style="List Bullet")
            _add_inline(para, ul_match.group(2))
            i += 1
            continue
        if ol_match:
            para = doc.add_paragraph(style="List Number")
            _add_inline(para, ol_match.group(2))
            i += 1
            continue

        if _re.match(r'^---+$', line.strip()):
            doc.add_paragraph("─" * 60)
            i += 1
            continue

        if not line.strip():
            i += 1
            continue

        para = doc.add_paragraph()
        _add_inline(para, line)
        i += 1

    for name in DIAGRAM_LABELS:
        if name in injected_diagrams:
            continue
        img_path = png_paths.get(name)
        if img_path and Path(img_path).exists():
            logger.warning("No heading matched for '%s' in DOCX — appending at end.", name)
            _insert_diagram_into_docx(doc, name, img_path)

    import io as _io
    buf = _io.BytesIO()
    doc.save(buf)
    logger.info("DOCX built (%d bytes)", buf.tell())
    return buf.getvalue()

def inject_diagrams_into_markdown(
    doc_md: str, png_paths: dict, images_subdir: str = "diagrams"
) -> tuple[str, dict]:
    """Reference each rendered diagram as a real image file (../diagrams/name.png),
    right after the heading it belongs to — same matching rules as the HTML/DOCX
    injectors. NOTE: this deliberately does NOT use base64 data: URIs. Most
    markdown renderers (GitHub, GitLab, VS Code preview, etc.) strip data: URIs
    from <img>/![]() for security, so a base64 blob just shows up as a wall of
    text instead of an image. Real files with relative paths render everywhere.

    Returns (markdown_text, {relative_path: source_path}) — the caller is
    responsible for copying each source_path to relative_path next to the .md."""
    png_paths = png_paths or {}
    injected: set = set()
    used_images: dict = {}
    out_lines: list[str] = []

    def _reference(name: str):
        img_path = png_paths.get(name)
        if not img_path or not Path(img_path).exists():
            return None
        rel_path = f"{images_subdir}/{name}.png"
        used_images[rel_path] = Path(img_path)
        return rel_path

    def _emit(name: str):
        rel_path = _reference(name)
        if not rel_path:
            return
        label = DIAGRAM_LABELS.get(name, name)
        out_lines.append("")
        out_lines.append(f"**{label}**")
        out_lines.append("")
        out_lines.append(f"![{label}]({rel_path})")
        injected.add(name)
        logger.info("Referenced '%s' diagram (%s) in markdown export.", name, rel_path)

    for line in doc_md.split("\n"):
        out_lines.append(line)
        heading_match = re.match(r'^(#{1,4})\s+(.*)', line)
        if not heading_match:
            continue
        heading_text = heading_match.group(2).strip()
        name = _diagram_keyword_match(heading_text, injected)
        if name:
            _emit(name)

    # Any diagram that never matched a heading still gets appended at the end,
    # same fallback behaviour as the HTML/DOCX injectors.
    for name in DIAGRAM_LABELS:
        if name not in injected:
            _emit(name)

    return "\n".join(out_lines), used_images

def _slugify_heading(text: str) -> str:
    """Best-effort GitHub-style heading slug (lowercase, spaces -> dashes,
    punctuation stripped). Most markdown viewers (GitHub, VS Code, Typora,
    Obsidian) auto-generate anchors this way, so '#' links in our TOC work
    without needing the viewer to support custom ids."""
    slug = re.sub(r'[^\w\s-]', '', text).strip().lower()
    slug = re.sub(r'[\s]+', '-', slug)
    return slug or "section"

def _build_markdown_toc(doc_md: str) -> str:
    seen: dict = {}
    entries = []
    for line in doc_md.split("\n"):
        m = re.match(r'^(#{1,3})\s+(.*)', line)
        if not m:
            continue
        level = len(m.group(1))
        text = m.group(2).strip()
        slug = _slugify_heading(text)
        count = seen.get(slug, 0)
        seen[slug] = count + 1
        if count:
            slug = f"{slug}-{count}"
        entries.append(f"{'  ' * (level - 1)}- [{text}](#{slug})")
    return "\n".join(entries)

def build_markdown_export(
    project_name: str,
    analysis_depth: str,
    arch_json: dict,
    doc_md: str,
    png_paths: dict,
) -> tuple[str, dict]:
    """Self-contained .md export: a cover block, a linked table of contents,
    then the document body with diagrams referenced as real image files
    (not base64 — see inject_diagrams_into_markdown for why). Returns
    (markdown_text, {relative_path: source_path}); the caller must copy each
    image to relative_path (e.g. 'diagrams/callgraph.png') next to the .md,
    or bundle both into a zip, for the images to actually show up."""
    generated_date = datetime.now().strftime("%d %B %Y · %H:%M")
    language = arch_json.get("language", "C/C++") if arch_json else "C/C++"
    file_count = len(arch_json.get("files", [])) if arch_json else 0

    cover = (
        f"# {project_name}\n\n"
        f"**Architecture & Design Review** — AI-Aided BSW Documentation\n\n"
        f"| | |\n|---|---|\n"
        f"| **Generated** | {generated_date} |\n"
        f"| **Depth** | {analysis_depth} |\n"
        f"| **Language** | {language} |\n"
        f"| **Files Analysed** | {file_count} |\n"
        f"| **Generator** | EmbeddedDocGen · Gemini Enterprise · Vertex AI |\n\n"
        "---\n"
    )

    toc_entries = _build_markdown_toc(doc_md)
    toc_block = f"## Table of Contents\n\n{toc_entries}\n\n---\n" if toc_entries else ""

    body, used_images = inject_diagrams_into_markdown(doc_md, png_paths)

    return f"{cover}\n{toc_block}\n{body}", used_images

# ── State machine: deterministic table + diagram ────────────────────────────
# Both of these read the SAME structured `state_machines` array from the
# Pass-1 JSON (states[].{name,description,entry_action,action,exit_action}
# and transitions[].{from,event,guard,to,action}), rather than trusting
# free-form prose from the LLM. That guarantees the printed table and the
# rendered diagram always agree with each other.
#
# Terminology used throughout this section (matches embedded FSM convention):
#   ENTRY  — entry_action : runs once, on entering the state
#   DO     — action       : the function/behaviour that executes while the
#                            FSM remains in / is processing the state
#   EXIT   — exit_action  : runs once, on leaving the state
#   IN     — event/guard  : the input condition that triggers a transition
#   Next State — to       : which state the transition goes to

def _normalize_literal_escapes(text) -> str:
    """Some extracted JSON string values contain a literal two-character
    '\\n' (backslash followed by the letter n) instead of an actual
    newline — e.g. because the model emitted a double-escaped "\\\\n"
    inside the JSON string it returned. json.loads() only converts a
    *single*-escaped "\\n" into a real newline character; a double-escaped
    one round-trips as the literal two characters '\\' and 'n', which
    aren't whitespace as far as regex \\s (or Python's .replace("\\n", ...))
    is concerned, so it was passing straight through every sanitizer and
    showing up as raw '\\n' garbage in both the tables and the diagram.
    Normalize both the real-newline and literal-backslash-n/r/t forms to a
    plain space up front, before anything else touches the text."""
    text = text or ""
    text = re.sub(r'\\[nrt]', ' ', text)  # literal two-char \n \r \t
    return text

def _md_table_cell(text) -> str:
    text = _normalize_literal_escapes(text)
    text = text.replace("|", "\\|").replace("\n", " ").strip()
    return text or "—"

def build_state_machine_tables_md(arch_json: dict) -> str:
    """Render every state machine in arch_json as markdown pipe-tables
    (State/Description/Entry/Exit, then From/Event-Guard/Next State/Action).
    These are picked up automatically by the existing markdown->HTML
    'tables' extension and by build_docx's own pipe-table parser, so no
    separate HTML/DOCX table-drawing code is needed."""
    state_machines = (arch_json or {}).get("state_machines") or []
    if not state_machines:
        return ""

    blocks = []
    for sm in state_machines:
        if not isinstance(sm, dict):
            continue
        name        = sm.get("name") or "State Machine"
        description = (sm.get("description") or "").strip()
        states      = sm.get("states") or []
        transitions = sm.get("transitions") or []
        if not states and not transitions:
            continue

        section = [f"#### {name} — State Reference"]
        if description:
            section.append(description)

        if states:
            section.append("")
            section.append(
                "| State | Description | Entry (ENTRY) | Function Executed In State (DO) | Exit (EXIT) |"
            )
            section.append("|---|---|---|---|---|")
            for s in states:
                if not isinstance(s, dict):
                    continue
                section.append(
                    f"| {_md_table_cell(s.get('name'))} "
                    f"| {_md_table_cell(s.get('description'))} "
                    f"| {_md_table_cell(s.get('entry_action'))} "
                    f"| {_md_table_cell(s.get('action'))} "
                    f"| {_md_table_cell(s.get('exit_action'))} |"
                )

        if transitions:
            section.append("")
            section.append(
                "| From State | Input Condition (IN: Event / Guard) | Next State | Action / Function on Transition |"
            )
            section.append("|---|---|---|---|")
            for t in transitions:
                if not isinstance(t, dict):
                    continue
                event_guard = " / ".join(x for x in [t.get("event"), t.get("guard")] if x)
                section.append(
                    f"| {_md_table_cell(t.get('from'))} "
                    f"| {_md_table_cell(event_guard)} "
                    f"| {_md_table_cell(t.get('to'))} "
                    f"| {_md_table_cell(t.get('action'))} |"
                )

        blocks.append("\n".join(section))

    return "\n\n".join(blocks)

def inject_state_machine_tables(doc_md: str, arch_json: dict) -> str:
    """Insert the state-machine reference table(s) right after the 'State
    Machine Analysis' heading in the Pass-2 markdown (falls back to
    appending at the end if that heading isn't present)."""
    table_md = build_state_machine_tables_md(arch_json)
    if not table_md:
        return doc_md

    keywords = DIAGRAM_HEADING_KEYWORDS.get("state_machine", [])
    lines = doc_md.split("\n")
    out: list[str] = []
    injected = False
    for line in lines:
        out.append(line)
        if injected:
            continue
        m = re.match(r'^(#{1,4})\s+(.*)', line)
        if m and any(kw in m.group(2).strip().lower() for kw in keywords):
            out.append("")
            out.append(table_md)
            injected = True

    if not injected:
        out.append("")
        out.append("#### State Machine Reference")
        out.append(table_md)

    return "\n".join(out)

def _sanitize_mermaid_id(name: str, seen: dict) -> str:
    base = re.sub(r'[^A-Za-z0-9_]', '_', name or "State").strip("_") or "State"
    if base[0].isdigit():
        base = f"s_{base}"
    n = seen.get(base, 0)
    seen[base] = n + 1
    return base if n == 0 else f"{base}_{n}"

def _diagram_line_cell(text: str) -> str:
    """Sanitize a value for use inside a Mermaid state-box/edge description
    line. NO length truncation is applied here on purpose — full names,
    full entry/exit/DO actions, and full transition conditions must always
    render completely; a wider box/edge label is preferable to silently
    losing information. What IS still stripped are characters that are
    structurally significant to Mermaid's own parser (not just visual
    punctuation), since these break rendering rather than just looking
    ugly:
      ';'  — statement separator. Leftover text after a ';' is parsed as a
             NEW top-level statement, which (if it doesn't match a known
             pattern) Mermaid silently treats as an implicit node
             declaration — producing a stray, disconnected floating box
             and corrupting the auto-layout bounding box for the whole
             diagram (this was the root cause of an earlier "syntax
             error" / clipped-boxes bug).
      ':'  — already reserved for the `id : description` syntax itself.
      '{' '}' — composite-state / directive delimiters.
      '"' '`' '|' — used in click-directive / edge-label syntax.
      '-->' / '->' — arrow tokens; a literal one inside text can be parsed
             as a real transition.
    Everything above is stripped rather than escaped, since Mermaid's
    description text has no escape mechanism — the safest fix is to never
    emit the character at all. Square brackets, parentheses, '!', '=' etc.
    are all left alone since they're safe here and often meaningful
    (array/pointer expressions in guard conditions)."""
    text = _normalize_literal_escapes(text)
    text = re.sub(r'\s+', ' ', text).strip()
    text = re.sub(r'--+>', ' to ', text)   # arrow-like sequences
    text = re.sub(r'[;:{}"`|]', '', text)  # structurally reserved chars
    text = re.sub(r'\s+', ' ', text).strip()
    return text

def _wrap_diagram_lines(text: str, width: int = 60) -> list[str]:
    """Wrap long text into multiple separate physical lines — returned as a
    real Python list, NOT joined with a literal '\\n'. Mermaid state-box
    description lines (the `id : text` syntax) do not auto-wrap a long
    single-line statement themselves, and there is no supported line-break
    escape within one `id : text` statement — a literal '\\n' in the .mmd
    source shows up as the literal two characters '\' and 'n' in the
    rendered box, not an actual line break (this was the cause of raw
    '\\n' text appearing in boxes). The correct way to put one long
    statement onto multiple visual lines is to repeat the `id : text`
    statement once per wrapped chunk — each becomes its own line in the
    box. This helper only computes the wrapped chunks; callers emit each
    one as its own separate diagram line.
    (Edge/transition labels are different: Mermaid already auto-wraps
    those on its own, so callers should NOT wrap them with this at all.)"""
    text = (text or "").strip()
    if not text:
        return []
    return textwrap.wrap(text, width=width, break_long_words=False, break_on_hyphens=False) or [text]

def _split_statements(text: str) -> list[str]:
    """Split a raw code-snippet field (e.g. 'fnCallbackOnExit(pvInputs);
    fnCallbackOnEntry(pvInputs);') into individual statements. Some states
    genuinely run more than one function (e.g. a transition-bookkeeping
    phase that fires both the outgoing state's exit callback AND the
    incoming state's entry callback) — cramming that into a single line
    either truncates real information or forces us to keep the raw ';'
    separators, which is exactly what broke Mermaid's parser before.
    Splitting up front means each statement gets its own clean diagram
    line, and nothing gets silently dropped."""
    parts = re.split(r'[;\n]+', text or "")
    return [p.strip() for p in parts if p.strip()]

def build_state_diagram_mmd(arch_json: dict) -> str:
    """Deterministically build a stateDiagram-v2 straight from the
    structured states/transitions arrays — same source data as the table,
    so they can never disagree, and no LLM round-trip needed for this
    diagram.

    Each state box shows its full, untruncated name plus one extra
    description line per statement (Mermaid supports multi-line state
    labels by repeating `id : text`):
        ENTRY: <entry_action>   — runs once on entering the state
        DO:    <action>         — function(s) executed while in the state
        EXIT:  <exit_action>    — runs once on leaving the state
    Each transition arrow is labelled with the FULL input condition that
    triggers it (`IN: event [guard]`), never cut short; the arrow's target
    state IS the next state the transition leads to — mermaid draws that
    relationship directly, so it doesn't need a separate label."""
    state_machines = (arch_json or {}).get("state_machines") or []
    if not state_machines:
        return ""

    seen_ids: dict = {}
    lines = ["stateDiagram-v2"]
    any_content = False

    for sm in state_machines:
        if not isinstance(sm, dict):
            continue
        states      = sm.get("states") or []
        transitions = sm.get("transitions") or []

        name_to_id: dict = {}
        state_by_name: dict = {}
        for s in states:
            if not isinstance(s, dict):
                continue
            nm = (s.get("name") or "").strip()
            if nm and nm not in name_to_id:
                name_to_id[nm] = _sanitize_mermaid_id(nm, seen_ids)
                state_by_name[nm] = s
        if not name_to_id:
            continue
        any_content = True

        initial = (sm.get("initial_state") or "").strip()
        if initial in name_to_id:
            lines.append(f"    [*] --> {name_to_id[initial]}")

        for nm, sid in name_to_id.items():
            s = state_by_name.get(nm, {})
            # Full name, uncut — no length limit at all. The box
            # auto-sizes to its content, so there's never a good reason
            # to truncate it.
            lines.append(f"    {sid} : {_diagram_line_cell(nm)}")

            for stmt in _split_statements(s.get("entry_action")):
                for i, chunk in enumerate(_wrap_diagram_lines(_diagram_line_cell(stmt))):
                    lines.append(f"    {sid} : {'ENTRY: ' if i == 0 else ''}{chunk}")
            for stmt in _split_statements(s.get("action")):
                for i, chunk in enumerate(_wrap_diagram_lines(_diagram_line_cell(stmt))):
                    lines.append(f"    {sid} : {'DO: ' if i == 0 else ''}{chunk}")
            for stmt in _split_statements(s.get("exit_action")):
                for i, chunk in enumerate(_wrap_diagram_lines(_diagram_line_cell(stmt))):
                    lines.append(f"    {sid} : {'EXIT: ' if i == 0 else ''}{chunk}")

        for t in transitions:
            if not isinstance(t, dict):
                continue
            src = (t.get("from") or "").strip()
            dst = (t.get("to") or "").strip()
            if src not in name_to_id or dst not in name_to_id:
                continue
            condition = " / ".join(x for x in [t.get("event"), t.get("guard")] if x)
            # No manual wrapping here — unlike state-box description lines,
            # Mermaid's edge-label renderer already auto-wraps long text on
            # its own (confirmed working correctly in practice); wrapping
            # it ourselves would just re-introduce the literal-'\n' bug for
            # no benefit.
            condition = _diagram_line_cell(condition)
            arrow = f"    {name_to_id[src]} --> {name_to_id[dst]}"
            lines.append(f"{arrow} : IN: {condition}" if condition else arrow)

    return "\n".join(lines) if any_content else ""

def _add_inline(para, text: str):
    import re as _re
    pattern = _re.compile(r'(\*\*(.+?)\*\*|`(.+?)`)')
    cursor = 0
    for m in pattern.finditer(text):
        if m.start() > cursor:
            para.add_run(text[cursor:m.start()])
        if m.group(0).startswith("**"):
            run = para.add_run(m.group(2))
            run.bold = True
        else:
            run = para.add_run(m.group(3))
            run.font.name = "Courier New"
            from docx.shared import Pt
            run.font.size = Pt(9)
            from docx.shared import RGBColor
            run.font.color.rgb = RGBColor(0x03, 0x69, 0xA1)
        cursor = m.end()
    if cursor < len(text):
        para.add_run(text[cursor:])