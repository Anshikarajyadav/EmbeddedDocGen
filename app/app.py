import io
import json
import logging
import re
import shutil
import sys
import os
import zipfile
from pathlib import Path

import streamlit as st

sys.path.insert(0, str(Path(__file__).parent))
if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
    _gtk3_bin = Path(__file__).resolve().parent.parent / "tools" / "gtk3" / "bin"
    if _gtk3_bin.is_dir():
        try:
            os.add_dll_directory(str(_gtk3_bin))
            print(f"[INFO] Registered GTK3 DLL directory: {_gtk3_bin}")
        except OSError as _e:
            print(f"[WARN] Failed to register GTK3 DLL directory: {_e}")
    else:
        print(f"[WARN] GTK3 bin folder not found at: {_gtk3_bin}")


from modules.file_ingestion import (
    bundle_sources_batched,
    extract_uploaded_files,
    get_grouped_sources,
    is_zip_upload,
)
from modules.gemini_client import GeminiClient
from modules.mermaid_renderer import (
    DIAGRAM_LABELS,
    render_diagrams,
    render_diagrams_png,
    write_mmd_files,
    mmdc_available,
)
from modules.pdf_generator import (
    build_docx,
    build_html_report,
    build_markdown_export,
    build_state_diagram_mmd,
    html_to_pdf,
    inject_diagrams_into_markdown,
    inject_state_machine_tables,
)
from modules.doxygen_runner import (
    doxygen_available,
    graphviz_available,
    run_doxygen_and_enrich,
    extract_module_dep_graph_mmd,
    get_enrichment_for_files,
    compute_module_stems,
    resolve_module_alias,
)

class StreamlitLogHandler(logging.Handler):
    def emit(self, record):
        msg = self.format(record)
        if "log_lines" in st.session_state:
            st.session_state.log_lines.append(msg)

def _setup_logging():
    root = logging.getLogger()
    root.setLevel(logging.DEBUG)
    if not any(isinstance(h, StreamlitLogHandler) for h in root.handlers):
        h = StreamlitLogHandler()
        h.setFormatter(logging.Formatter("%(levelname)s  %(name)s  %(message)s"))
        root.addHandler(h)
    if not any(
        isinstance(h, logging.StreamHandler) and h.stream is sys.stderr
        for h in root.handlers
    ):
        sh = logging.StreamHandler(sys.stderr)
        sh.setLevel(logging.INFO)
        sh.setFormatter(logging.Formatter("%(levelname)s %(name)s %(message)s"))
        root.addHandler(sh)

_setup_logging()
logger = logging.getLogger(__name__)

OUTPUT_DIR = Path(__file__).resolve().parent / "generated"
OUTPUT_DIR.mkdir(exist_ok=True)

DEP_GRAPH_MODE = "Module Dependency Graph"

st.set_page_config(
    page_title="EmbeddedDocGen",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown("""
<style>
:root {
    --bg-dark:    #0f172a;
    --bg-card:    #1e293b;
    --accent:     #0ea5e9;
    --accent2:    #6366f1;
    --text-main:  #f1f5f9;
    --text-muted: #94a3b8;
    --border:     #334155;
}
.stApp { background: var(--bg-dark); color: var(--text-main); }
[data-testid="stSidebar"] { background: var(--bg-card); border-right: 1px solid var(--border); }
.log-panel  { background: #020617; border: 1px solid var(--border); border-radius: 6px; padding: 0.75rem 1rem; font-family: 'Courier New', monospace; font-size: 0.75rem; color: #94a3b8; max-height: 220px; overflow-y: auto; line-height: 1.6; }
.log-line-info    { color: #38bdf8; }
.log-line-warning { color: #fbbf24; }
.log-line-error   { color: #f87171; }
.log-line-debug   { color: #64748b; }
.stButton > button { background: linear-gradient(135deg, var(--accent), var(--accent2)); color: white; border: none; border-radius: 6px; font-weight: 600; padding: 0.5rem 1.5rem; }
.stDownloadButton > button { background: linear-gradient(135deg, #059669, #0d9488); color: white; border: none; border-radius: 6px; font-weight: 600; width: 100%; }
.stProgress > div > div { background: var(--accent); }
.svg-preview { background: white; border: 1px solid #334155; border-radius: 8px; padding: 12px; text-align: center; margin-bottom: 1rem; }
.svg-preview svg { width: 100%; height: auto; max-height: 400px; }
</style>
""", unsafe_allow_html=True)

def _init_state():
    defaults = {
        "log_lines":          [],
        "arch_json":          None,
        "doc_md":             None,
        "doc_md_export":      None,
        "md_images":          None,
        "mmd_sources":        None,
        "svg_paths":          None,
        "html_report":        None,
        "pdf_path":           None,
        "docx_bytes":         None,
        "doxygen_html_zip":   None,
        "zip_mode":           False,
        "zip_results":        [],
        "zip_md_bundle":      None,
        "zip_pdf_bundle":     None,
        "zip_docx_bundle":    None,
        "dep_graph_mmd":      None,
        "dep_graph_svg":      None,
        "run_complete":       False,
        "last_mode":          None,
    }
    for k, v in defaults.items():
        if k not in st.session_state:
            st.session_state[k] = v

_init_state()

with st.sidebar:
    st.markdown("**EmbeddedDocGen**")
    st.caption("Connected via Google Cloud ADC")
    st.divider()

    project_name = st.text_input(
        "Project name",
        value="BSW_Library",
        placeholder="e.g. AUTOSAR_CAN_Driver",
    )

    analysis_depth = st.selectbox(
        "Analysis mode",
        ["Architecture Review", DEP_GRAPH_MODE],
        index=0,
        help=(
            "Architecture Review — full design-review document with "
            "function analysis, state machines, call graphs, and PDF/DOCX output.\n\n"
            "Module Dependency Graph — a cross-module include dependency map "
            "built directly from Doxygen XML, no AI calls, no PDF/DOCX."
        ),
    )

    st.divider()

    doxy_ok = doxygen_available()
    dot_ok  = graphviz_available()
    mmdc_ok = mmdc_available()

    st.caption(f"Doxygen: {'available' if doxy_ok else 'not found'}")
    if doxy_ok:
        st.caption(f"Call graphs: {'enabled (Graphviz found)' if dot_ok else 'disabled (Graphviz not found)'}")
    st.caption(f"Mermaid CLI (mmdc): {'available' if mmdc_ok else 'not found'}")

st.title("EmbeddedDocGen")
st.caption("AI-aided BSW documentation — Doxygen + Gemini + Mermaid")

st.subheader("Upload source files")
st.caption(
    "Upload .c / .h / .cpp files, or a single .zip. A zip groups files "
    "sharing the same stem (uart.c + uart.h) into one module."
)

uploaded_files = st.file_uploader(
    "Drop files here",
    type=["c", "cpp", "h", "hpp", "zip"],
    accept_multiple_files=True,
    label_visibility="collapsed",
)

if uploaded_files:
    if is_zip_upload(uploaded_files):
        st.caption("ZIP mode — files sharing a stem will be grouped into one module.")
    names = [f.name for f in uploaded_files]
    st.caption(f"{len(names)} file(s): " + ", ".join(names[:8]) + ("…" if len(names) > 8 else ""))

st.divider()

run_analysis = st.button("Analyse & generate docs")

progress_bar = st.progress(0, text="Waiting to start")
status_box   = st.empty()
log_expander = st.expander("Processing logs", expanded=False)

def _render_logs():
    lines_html = []
    for line in st.session_state.log_lines[-120:]:
        lvl = "debug"
        if "ERROR" in line: lvl = "error"
        elif "WARNING" in line: lvl = "warning"
        elif "INFO" in line: lvl = "info"
        lines_html.append(f'<div class="log-line-{lvl}">{line}</div>')
    with log_expander:
        st.markdown('<div class="log-panel">' + "\n".join(lines_html) + "</div>", unsafe_allow_html=True)

def _render_svg_preview(svg_path):
    try:
        svg = svg_path.read_text(encoding="utf-8")
        svg = re.sub(r'<\?xml[^>]*\?>', '', svg).strip()
        st.markdown(f'<div class="svg-preview">{svg}</div>', unsafe_allow_html=True)
    except Exception as exc:
        st.warning(f"Could not render diagram: {exc}")

def _render_inline_svg(svg_content):
    svg = re.sub(r'<\?xml[^>]*\?>', '', svg_content).strip()
    st.markdown(f'<div class="svg-preview">{svg}</div>', unsafe_allow_html=True)

def _merge_arch_jsons(arch_jsons):
    if not arch_jsons:
        return {}
    merged = {
        "project_summary":    arch_jsons[0].get("project_summary", ""),
        "language":           arch_jsons[0].get("language", "C/C++"),
        "files":              [],
        "state_machines":     [],
        "modules":            [],
        "isr_list":           [],
    }
    for aj in arch_jsons:
        merged["files"]             += aj.get("files", [])
        merged["state_machines"]    += aj.get("state_machines", [])
        merged["modules"]           += aj.get("modules", [])
        merged["isr_list"]          += aj.get("isr_list", [])
    return merged

def _resolve_group_stem(file_names, module_stems):
    """Given a module group's file_names (as produced by get_grouped_sources),
    figure out which dependency-graph node stem it corresponds to — prefer
    an implementation file's stem, then resolve through the same
    singular/plural alias logic the graph itself uses, so the two line up."""
    IMPL_EXT = {".c", ".cpp", ".cc", ".cxx"}
    candidates = []
    for fname in file_names:
        p = Path(fname)
        parts = p.parts
        inner = Path(*parts[1:]) if len(parts) >= 2 and parts[0].endswith(".zip") else p
        candidates.append((inner.suffix.lower() in IMPL_EXT, inner.stem.lower()))
    if not candidates:
        return None
    candidates.sort(key=lambda t: not t[0])  # impl files first
    return resolve_module_alias(candidates[0][1], module_stems)

def _run_pipeline_for_bundle(client, source_bundle, enrichment, file_label, output_subdir):
    output_subdir.mkdir(parents=True, exist_ok=True)
    enriched_bundle = source_bundle + enrichment

    arch_json = client.pass1_extract_architecture(enriched_bundle)
    (output_subdir / "architecture.json").write_text(json.dumps(arch_json, indent=2), encoding="utf-8")

    doc_md = client.pass2_generate_documentation(arch_json, project_name, analysis_depth)
    doc_md = inject_state_machine_tables(doc_md, arch_json)
    (output_subdir / "documentation.md").write_text(doc_md, encoding="utf-8")

    try:
        mmd_sources = client.pass3_generate_mermaid(arch_json)
    except Exception as exc:
        logger.error(
            "Pass 3 (diagrams) failed for '%s': %s — continuing without diagrams.",
            file_label, exc,
        )
        mmd_sources = {"workflow": "", "callgraph": "", "dependency": "", "state_machine": ""}

    # Prefer the deterministic state diagram (built from the same structured
    # JSON as the reference table) over the LLM-authored one, whenever we
    # have structured state data — keeps table and diagram guaranteed in sync.
    det_state_diagram = build_state_diagram_mmd(arch_json)
    if det_state_diagram:
        mmd_sources["state_machine"] = det_state_diagram

    mmd_paths   = write_mmd_files(mmd_sources, output_subdir)
    svg_paths   = render_diagrams(mmd_paths, output_subdir)
    png_paths   = render_diagrams_png(mmd_paths, output_subdir)

    doc_md_export, md_images = build_markdown_export(
        project_name=f"{project_name} - {file_label}",
        analysis_depth=analysis_depth,
        arch_json=arch_json,
        doc_md=doc_md,
        png_paths=png_paths,
    )
    (output_subdir / "documentation.md").write_text(doc_md_export, encoding="utf-8")
    for rel_path, src_path in md_images.items():
        dest = output_subdir / rel_path
        dest.parent.mkdir(parents=True, exist_ok=True)
        try:
            shutil.copy(src_path, dest)
        except Exception as exc:
            logger.warning("Could not copy diagram '%s' next to markdown: %s", rel_path, exc)

    html_report = build_html_report(
        project_name=f"{project_name} - {file_label}",
        analysis_depth=analysis_depth,
        doc_markdown=doc_md,
        svg_paths=svg_paths,
        arch_json=arch_json,
    )
    (output_subdir / "report.html").write_text(html_report, encoding="utf-8")

    pdf_path  = html_to_pdf(html_report, output_subdir / "final_report.pdf")
    pdf_bytes = pdf_path.read_bytes()

    docx_bytes = build_docx(
        project_name=f"{project_name} - {file_label}",
        doc_markdown=doc_md,
        arch_json=arch_json,
        analysis_depth=analysis_depth,
        png_paths=png_paths,
    )
    if docx_bytes:
        (output_subdir / "report.docx").write_bytes(docx_bytes)

    return dict(
        arch_json=arch_json, doc_md=doc_md, doc_md_export=doc_md_export,
        md_images=md_images, mmd_sources=mmd_sources,
        svg_paths=svg_paths, html_report=html_report,
        pdf_path=pdf_path, pdf_bytes=pdf_bytes, docx_bytes=docx_bytes,
    )

def _build_download_zips(zip_results):
    md_buf = io.BytesIO(); pdf_buf = io.BytesIO(); docx_buf = io.BytesIO()
    with (
        zipfile.ZipFile(md_buf,   "w", zipfile.ZIP_DEFLATED) as zmd,
        zipfile.ZipFile(pdf_buf,  "w", zipfile.ZIP_DEFLATED) as zpdf,
        zipfile.ZipFile(docx_buf, "w", zipfile.ZIP_DEFLATED) as zdocx,
    ):
        for item in zip_results:
            folder    = re.sub(r'[^\w/]', '_', item["module_label"]).strip("/")
            safe_name = item["safe_name"]
            zmd.writestr(f"{folder}/{safe_name}.md", item["doc_md_export"].encode("utf-8"))
            for rel_path, src_path in item.get("md_images", {}).items():
                if src_path and Path(src_path).exists():
                    zmd.write(src_path, f"{folder}/{rel_path}")
            if item["pdf_bytes"]:
                zpdf.writestr(f"{folder}/{safe_name}.pdf", item["pdf_bytes"])
            if item["docx_bytes"]:
                zdocx.writestr(f"{folder}/{safe_name}.docx", item["docx_bytes"])
    return dict(md_zip=md_buf.getvalue(), pdf_zip=pdf_buf.getvalue(), docx_zip=docx_buf.getvalue())

def _zip_markdown_bundle(md_filename: str, md_text: str, images: dict) -> bytes:
    """Bundle a .md file with its real diagram images into a single .zip —
    the only way to ship both together, since a lone .md can't carry images."""
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(md_filename, md_text.encode("utf-8"))
        for rel_path, src_path in (images or {}).items():
            if src_path and Path(src_path).exists():
                zf.write(src_path, rel_path)
    return buf.getvalue()

def _clear_generated_dir():
    for sub in ("per_module", "dep_graph", "doxygen"):
        shutil.rmtree(OUTPUT_DIR / sub, ignore_errors=True)
    for f in OUTPUT_DIR.glob("*"):
        if f.is_file():
            try:
                f.unlink()
            except OSError:
                pass

if run_analysis:
    if not uploaded_files:
        st.error("Upload at least one BSW source file.")
        st.stop()

    for key in ("log_lines","run_complete","zip_results","dep_graph_mmd","dep_graph_svg","doxygen_html_zip"):
        st.session_state[key] = [] if key == "log_lines" else (
            False if key == "run_complete" else
            [] if key == "zip_results" else None
        )

    _clear_generated_dir()

    def _step(pct, msg):
        progress_bar.progress(pct, text=msg)
        status_box.info(msg)
        _render_logs()

    try:
        _step(2, "Extracting source files")
        sources = extract_uploaded_files(uploaded_files)
        if not sources:
            st.error("No C/C++ source files found.")
            st.stop()
        logger.info("Total source files: %d", len(sources))

        _step(8, "Running Doxygen")
        doxy_work_dir = OUTPUT_DIR / "doxygen"
        enrichment_map, doxy_html_zip, xml_dir = run_doxygen_and_enrich(sources, project_name, doxy_work_dir)
        st.session_state.doxygen_html_zip = doxy_html_zip if doxy_html_zip else None
        if enrichment_map:
            logger.info("Doxygen enrichment ready for %d file(s).", len(enrichment_map))
        else:
            logger.info("No Doxygen enrichment available.")

        if analysis_depth == DEP_GRAPH_MODE:
            _step(30, "Building module dependency graph")
            dep_mmd = extract_module_dep_graph_mmd(xml_dir, sources)
            if dep_mmd:
                dep_dir  = OUTPUT_DIR / "dep_graph"
                dep_dir.mkdir(exist_ok=True)
                mmd_path = dep_dir / "dependency.mmd"
                mmd_path.write_text(dep_mmd, encoding="utf-8")
                svg_paths_dep = render_diagrams({"dependency": mmd_path}, dep_dir)
                dep_svg_path  = svg_paths_dep.get("dependency")
                dep_svg = dep_svg_path.read_text(encoding="utf-8") if (
                    dep_svg_path and Path(dep_svg_path).exists()
                ) else ""
            else:
                dep_mmd = ""
                dep_svg = ""
                logger.warning("No include dependency data found in XML.")
            st.session_state.dep_graph_mmd = dep_mmd
            st.session_state.dep_graph_svg = dep_svg

        if analysis_depth == DEP_GRAPH_MODE:
            st.session_state.zip_mode = False
            st.session_state.last_mode = DEP_GRAPH_MODE
            _step(100, "Dependency graph generated")
            status_box.success("Module dependency graph generated.")
            st.session_state.run_complete = True

        else:
            client   = GeminiClient()
            zip_mode = is_zip_upload(uploaded_files)
            st.session_state.zip_mode = zip_mode

            if zip_mode:
                grouped      = get_grouped_sources(sources)
                total_groups = len(grouped)
                zip_results = []
                module_stems = compute_module_stems(sources)
                module_report_paths: dict = {}

                for idx, (module_label, file_names, bundle_text) in enumerate(grouped):
                    pct_s = 15 + int((idx / total_groups) * 72)
                    pct_e = 15 + int(((idx + 1) / total_groups) * 72)
                    safe_name  = re.sub(r'[^\w]', '_', module_label).strip("_")
                    short_name = Path(module_label).name

                    _step(pct_s, f"Module {idx+1}/{total_groups} - {module_label}")
                    logger.info("Module %d/%d: %s files: %s", idx+1, total_groups, module_label, file_names)

                    scoped_enrichment = get_enrichment_for_files(enrichment_map, file_names)
                    out_sub = OUTPUT_DIR / "per_module" / safe_name
                    try:
                        result = _run_pipeline_for_bundle(client, bundle_text, scoped_enrichment, module_label, out_sub)
                        zip_results.append(dict(
                            module_label=module_label, file_names=file_names,
                            short_name=short_name, safe_name=safe_name,
                            doc_md=result["doc_md"], doc_md_export=result["doc_md_export"],
                            md_images=result["md_images"],
                            pdf_bytes=result["pdf_bytes"],
                            docx_bytes=result["docx_bytes"], arch_json=result["arch_json"],
                            svg_paths=result["svg_paths"], mmd_sources=result["mmd_sources"],
                        ))
                        report_html = out_sub / "report.html"
                        if report_html.exists():
                            group_stem = _resolve_group_stem(file_names, module_stems)
                            if group_stem:
                                module_report_paths[group_stem] = report_html
                    except Exception as exc:
                        logger.error("Failed for %s: %s", module_label, exc)
                        zip_results.append(dict(
                            module_label=module_label, file_names=file_names,
                            short_name=short_name, safe_name=safe_name,
                            doc_md=f"# Error\n\n```\n{exc}\n```",
                            doc_md_export=f"# Error\n\n```\n{exc}\n```",
                            md_images={},
                            pdf_bytes=b"", docx_bytes=b"",
                            arch_json={}, svg_paths={}, mmd_sources={},
                        ))
                    progress_bar.progress(pct_e, text=f"{idx+1}/{total_groups} done")

                st.session_state.zip_results = zip_results

                _step(88, "Building module dependency graph")
                click_links = {
                    stem: path.resolve().as_uri()
                    for stem, path in module_report_paths.items()
                }
                dep_mmd = extract_module_dep_graph_mmd(xml_dir, sources, click_links=click_links)
                dep_svg = ""
                if dep_mmd:
                    dep_dir  = OUTPUT_DIR / "dep_graph"
                    dep_dir.mkdir(exist_ok=True)
                    mmd_path = dep_dir / "dependency.mmd"
                    mmd_path.write_text(dep_mmd, encoding="utf-8")
                    svg_paths_dep = render_diagrams({"dependency": mmd_path}, dep_dir)
                    dep_svg_path  = svg_paths_dep.get("dependency")
                    dep_svg = dep_svg_path.read_text(encoding="utf-8") if (
                        dep_svg_path and Path(dep_svg_path).exists()
                    ) else ""
                st.session_state.dep_graph_mmd = dep_mmd
                st.session_state.dep_graph_svg = dep_svg

                _step(90, "Building download archives")
                zips = _build_download_zips(zip_results)
                st.session_state.zip_md_bundle   = zips["md_zip"]
                st.session_state.zip_pdf_bundle  = zips["pdf_zip"]
                st.session_state.zip_docx_bundle = zips["docx_zip"]

                if zip_results:
                    last = zip_results[-1]
                    st.session_state.arch_json   = last["arch_json"]
                    st.session_state.doc_md      = last["doc_md"]
                    st.session_state.svg_paths   = last["svg_paths"]
                    st.session_state.mmd_sources = last["mmd_sources"]

            else:
                batches = bundle_sources_batched(sources)
                total_b = len(batches)
                arch_jsons = []
                doc_mds    = []

                for bidx, (file_names, bundle_text) in enumerate(batches):
                    pct = 20 + int((bidx / total_b) * 40)
                    scoped_enrichment = get_enrichment_for_files(enrichment_map, file_names)

                    _step(pct, f"Pass 1 - batch {bidx+1}/{total_b}")
                    try:
                        aj = client.pass1_extract_architecture(bundle_text + scoped_enrichment)
                    except Exception as exc:
                        logger.error("Pass 1 failed for batch %d/%d: %s", bidx+1, total_b, exc)
                        aj = {
                            "project_summary": f"Batch {bidx+1} failed: {exc}",
                            "language": "Unknown", "files": [], "state_machines": [],
                            "modules": [], "isr_list": [],
                        }
                    arch_jsons.append(aj)

                    _step(pct + 5, f"Pass 2 - batch {bidx+1}/{total_b}")
                    try:
                        doc_mds.append(client.pass2_generate_documentation(aj, project_name, analysis_depth))
                    except Exception as exc:
                        logger.error("Pass 2 failed for batch %d/%d: %s", bidx+1, total_b, exc)
                        doc_mds.append(f"## Batch {bidx+1} - generation failed\n\n```\n{exc}\n```")

                arch_json = _merge_arch_jsons(arch_jsons)
                doc_md    = "\n\n---\n\n".join(doc_mds)
                doc_md    = inject_state_machine_tables(doc_md, arch_json)
                st.session_state.arch_json = arch_json
                st.session_state.doc_md    = doc_md

                (OUTPUT_DIR / "architecture.json").write_text(json.dumps(arch_json, indent=2), encoding="utf-8")
                (OUTPUT_DIR / "documentation.md").write_text(doc_md, encoding="utf-8")

                _step(65, "Generating diagrams")
                try:
                    mmd_sources = client.pass3_generate_mermaid(arch_json)
                except Exception as exc:
                    logger.error(
                        "Pass 3 (diagrams) failed: %s — continuing without diagrams.", exc
                    )
                    mmd_sources = {"workflow": "", "callgraph": "", "dependency": "", "state_machine": ""}

                det_state_diagram = build_state_diagram_mmd(arch_json)
                if det_state_diagram:
                    mmd_sources["state_machine"] = det_state_diagram

                st.session_state.mmd_sources = mmd_sources
                mmd_paths = write_mmd_files(mmd_sources, OUTPUT_DIR)

                _step(75, "Rendering diagrams")
                svg_paths = render_diagrams(mmd_paths, OUTPUT_DIR)
                png_paths = render_diagrams_png(mmd_paths, OUTPUT_DIR)
                st.session_state.svg_paths = svg_paths

                doc_md_export, md_images = build_markdown_export(
                    project_name=project_name,
                    analysis_depth=analysis_depth,
                    arch_json=arch_json,
                    doc_md=doc_md,
                    png_paths=png_paths,
                )
                st.session_state.doc_md_export = doc_md_export
                st.session_state.md_images = md_images
                (OUTPUT_DIR / "documentation.md").write_text(doc_md_export, encoding="utf-8")
                for rel_path, src_path in md_images.items():
                    dest = OUTPUT_DIR / rel_path
                    dest.parent.mkdir(parents=True, exist_ok=True)
                    try:
                        shutil.copy(src_path, dest)
                    except Exception as exc:
                        logger.warning("Could not copy diagram '%s' next to markdown: %s", rel_path, exc)

                _step(83, "Building HTML report")
                html_report = build_html_report(
                    project_name=project_name, analysis_depth=analysis_depth,
                    doc_markdown=doc_md, svg_paths=svg_paths, arch_json=arch_json,
                )
                st.session_state.html_report = html_report
                (OUTPUT_DIR / "report.html").write_text(html_report, encoding="utf-8")

                _step(90, "Building PDF")
                pdf_path = html_to_pdf(html_report, OUTPUT_DIR / "final_report.pdf")
                st.session_state.pdf_path = pdf_path

                _step(95, "Building DOCX")
                docx_bytes = build_docx(
                    project_name=project_name, doc_markdown=doc_md,
                    arch_json=arch_json, analysis_depth=analysis_depth,
                    png_paths=png_paths,
                )
                st.session_state.docx_bytes = docx_bytes
                if docx_bytes:
                    (OUTPUT_DIR / "report.docx").write_bytes(docx_bytes)

            st.session_state.last_mode = "Architecture Review"
            _step(100, "Generation complete")
            status_box.success("Documentation generated.")
            st.session_state.run_complete = True

    except Exception as exc:
        logger.error("Pipeline error: %s", exc, exc_info=True)
        status_box.error(f"Error: {exc}")
        _render_logs()

if st.session_state.run_complete:
    _render_logs()
    st.divider()
    result_mode = st.session_state.last_mode

    if result_mode == DEP_GRAPH_MODE:
        st.subheader("Module dependency graph")
        st.caption(
            "Deterministic include dependency map, parsed from Doxygen XML. "
            "Click a node to open its Doxygen page (new tab). Circular "
            "dependencies are highlighted in red."
        )
        if st.session_state.dep_graph_svg:
            _render_inline_svg(st.session_state.dep_graph_svg)
            st.download_button(
                "Download dependency graph (.svg)",
                data=st.session_state.dep_graph_svg.encode("utf-8"),
                file_name=f"{project_name}_module_dependency_graph.svg",
                mime="image/svg+xml",
            )
        elif st.session_state.dep_graph_mmd:
            st.code(st.session_state.dep_graph_mmd, language="text")
            st.info("SVG rendering failed - Mermaid source shown above.")
        else:
            st.warning(
                "No include dependency data found. Requires Doxygen on PATH and "
                "source files with #include directives referencing other uploaded files."
            )
        if st.session_state.dep_graph_mmd:
            with st.expander("View Mermaid source"):
                st.code(st.session_state.dep_graph_mmd, language="text")
        st.divider()

    if st.session_state.doxygen_html_zip:
        with st.expander("Doxygen reference documentation", expanded=False):
            st.download_button(
                "Download Doxygen HTML reference (.zip)",
                data=st.session_state.doxygen_html_zip,
                file_name=f"{project_name}_doxygen_reference.zip",
                mime="application/zip",
            )

    if result_mode != DEP_GRAPH_MODE:

        if st.session_state.zip_mode and st.session_state.zip_results:
            zip_results = st.session_state.zip_results
            st.subheader(f"Downloads - {len(zip_results)} module(s)")

            col1, col2, col3 = st.columns(3)
            with col1:
                st.download_button("All Markdown (.zip)", data=st.session_state.zip_md_bundle,
                    file_name=f"{project_name}_all_markdown.zip", mime="application/zip", use_container_width=True)
            with col2:
                st.download_button("All PDF (.zip)", data=st.session_state.zip_pdf_bundle,
                    file_name=f"{project_name}_all_pdf.zip", mime="application/zip", use_container_width=True)
            with col3:
                st.download_button("All DOCX (.zip)", data=st.session_state.zip_docx_bundle,
                    file_name=f"{project_name}_all_docx.zip", mime="application/zip", use_container_width=True)

            st.caption("Folder structure mirrors module grouping, e.g. src/driver/uart/uart.pdf")
            st.divider()

            if st.session_state.dep_graph_svg:
                st.subheader("Module dependency graph")
                st.caption(
                    "Click a node to open that module's AI-generated report (new tab). "
                    "Circular dependencies are highlighted in red."
                )
                _render_inline_svg(st.session_state.dep_graph_svg)
                st.download_button(
                    "Download dependency graph (.svg)",
                    data=st.session_state.dep_graph_svg.encode("utf-8"),
                    file_name=f"{project_name}_module_dependency_graph.svg",
                    mime="image/svg+xml",
                )
                st.divider()
            elif st.session_state.dep_graph_mmd == "":
                st.info(
                    "No include dependency data found for the module graph "
                    "(requires Doxygen on PATH and #include references between uploaded files)."
                )
                st.divider()

            st.subheader("Per-module downloads")
            for item in zip_results:
                label      = item["module_label"]
                file_names = item.get("file_names", [])
                safe       = item["safe_name"]
                with st.expander(f"{label} ({len(file_names)} file(s))"):
                    st.caption(", ".join(Path(f).name for f in file_names))
                    c1, c2, c3 = st.columns(3)
                    with c1:
                        md_zip_bytes = _zip_markdown_bundle(
                            f"{safe}.md", item["doc_md_export"], item.get("md_images", {})
                        )
                        st.download_button("Markdown (.zip)", data=md_zip_bytes,
                            file_name=f"{safe}_markdown.zip", mime="application/zip",
                            key=f"md_{safe}", use_container_width=True)
                    with c2:
                        if item["pdf_bytes"]:
                            st.download_button("PDF", data=item["pdf_bytes"], file_name=f"{safe}.pdf",
                                mime="application/pdf", key=f"pdf_{safe}", use_container_width=True)
                        else:
                            st.warning("PDF failed.")
                    with c3:
                        if item["docx_bytes"]:
                            st.download_button("Word (.docx)", data=item["docx_bytes"], file_name=f"{safe}.docx",
                                mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                                key=f"docx_{safe}", use_container_width=True)
                        else:
                            st.warning("DOCX failed.")
                    if item.get("doc_md"):
                        preview = item["doc_md"][:3000]
                        if len(item["doc_md"]) > 3000:
                            preview += "\n\n(truncated)"
                        st.markdown(preview)

            if st.session_state.svg_paths:
                with st.expander("Diagrams - last module", expanded=False):
                    cols = st.columns(2)
                    for i, (name, label) in enumerate(DIAGRAM_LABELS.items()):
                        p = st.session_state.svg_paths.get(name)
                        with cols[i % 2]:
                            st.markdown(f"**{label}**")
                            if p and Path(p).exists():
                                _render_svg_preview(Path(p))
                            else:
                                st.warning(f"Not rendered: {name}")

        else:
            st.subheader("Download report")
            c1, c2, c3 = st.columns(3)
            with c1:
                if st.session_state.doc_md_export:
                    md_zip_bytes = _zip_markdown_bundle(
                        "documentation.md",
                        st.session_state.doc_md_export,
                        st.session_state.md_images or {},
                    )
                    st.download_button("Markdown (.zip)", data=md_zip_bytes,
                        file_name=f"{project_name}_design_review_markdown.zip",
                        mime="application/zip", use_container_width=True)
            with c2:
                pp = st.session_state.pdf_path
                if pp and Path(pp).exists():
                    st.download_button("PDF", data=Path(pp).read_bytes(),
                        file_name=f"{project_name}_design_review.pdf", mime="application/pdf", use_container_width=True)
            with c3:
                if st.session_state.docx_bytes:
                    st.download_button("Word (.docx)", data=st.session_state.docx_bytes,
                        file_name=f"{project_name}_design_review.docx",
                        mime="application/vnd.openxmlformats-officedocument.wordprocessingml.document",
                        use_container_width=True)
            st.divider()

            if st.session_state.doc_md:
                with st.expander("Documentation preview", expanded=True):
                    st.caption("Diagrams are shown separately below — the downloaded .zip has them embedded as real image links.")
                    st.markdown(st.session_state.doc_md, unsafe_allow_html=False)

            if st.session_state.svg_paths:
                with st.expander("Architecture diagrams", expanded=True):
                    cols = st.columns(2)
                    for i, (name, label) in enumerate(DIAGRAM_LABELS.items()):
                        p = st.session_state.svg_paths.get(name)
                        with cols[i % 2]:
                            st.markdown(f"**{label}**")
                            if p and Path(p).exists():
                                _render_svg_preview(Path(p))
                                with st.expander(f"View {name}.mmd source"):
                                    st.code(st.session_state.mmd_sources.get(name, ""), language="text")
                            else:
                                st.warning(f"Not rendered: {name}")

            if st.session_state.arch_json:
                with st.expander("Architecture JSON (Pass 1 output)"):
                    st.json(st.session_state.arch_json)

    with st.expander("Generated files on disk"):
        rows = []
        for f in sorted(OUTPUT_DIR.rglob("*")):
            if not f.is_file():
                continue
            sz = f.stat().st_size
            rows.append({"File": str(f.relative_to(OUTPUT_DIR)), "Size": f"{sz//1024} KB" if sz >= 1024 else f"{sz} B"})
        if rows:
            st.table(rows)
        if st.button("Clear generated files on disk"):
            shutil.rmtree(OUTPUT_DIR, ignore_errors=True)
            OUTPUT_DIR.mkdir(exist_ok=True)
            st.success("Cleared.")
            st.rerun()