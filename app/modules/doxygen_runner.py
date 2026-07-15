import io
import logging
import re
import shutil
import subprocess
import xml.etree.ElementTree as ET
import zipfile
from collections import defaultdict
from pathlib import Path

logger = logging.getLogger(__name__)


def doxygen_available() -> bool:
    return shutil.which("doxygen") is not None


def graphviz_available() -> bool:
    return shutil.which("dot") is not None


_DOXYFILE = """\
PROJECT_NAME           = "{project_name}"
OUTPUT_DIRECTORY       = "{output_dir}"
INPUT                  = "{input_dir}"
RECURSIVE              = YES
EXTRACT_ALL            = YES
EXTRACT_PRIVATE        = YES
EXTRACT_STATIC         = YES
GENERATE_HTML          = YES
GENERATE_LATEX         = NO
GENERATE_XML           = YES
HTML_OUTPUT            = html
XML_OUTPUT             = xml
HAVE_DOT               = {have_dot}
CALL_GRAPH             = {have_dot}
CALLER_GRAPH           = {have_dot}
INCLUDE_GRAPH          = {have_dot}
INCLUDED_BY_GRAPH      = {have_dot}
DOT_IMAGE_FORMAT       = svg
INTERACTIVE_SVG        = NO
GENERATE_TREEVIEW      = YES
HTML_COLORSTYLE        = LIGHT
QUIET                  = YES
WARN_IF_UNDOCUMENTED   = NO
FILE_PATTERNS          = *.c *.cpp *.h *.hpp *.cc *.cxx *.hxx
OPTIMIZE_OUTPUT_FOR_C  = YES
TYPEDEF_HIDES_STRUCT   = YES
SORT_MEMBER_DOCS       = YES
"""


def _sanitize_project_name(name: str) -> str:
    cleaned = re.sub(r'[\r\n"\\]+', " ", name or "").strip()[:120]
    return cleaned or "BSW_Project"


def _is_safe_subpath(dest: Path, root: Path) -> bool:
    try:
        dest.resolve().relative_to(root.resolve())
        return True
    except ValueError:
        return False


def _write_sources(sources: dict[str, str], src_dir: Path) -> None:
    src_root = src_dir.resolve()
    for display_name, text in sources.items():
        p     = Path(display_name)
        parts = p.parts
        inner = Path(*parts[1:]) if len(parts) >= 2 and parts[0].endswith(".zip") else p
        dest  = src_dir / inner
        if not _is_safe_subpath(dest, src_root):
            logger.warning("Refusing to write outside source root: %s", display_name)
            continue
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_text(text, encoding="utf-8")


def _run_doxygen_subprocess(base: Path, project_name: str, src_dir: Path, out_dir: Path) -> bool:
    import platform

    have_dot = "YES" if graphviz_available() else "NO"
    doxyfile = base / "Doxyfile"
    doxyfile.write_text(
        _DOXYFILE.format(
            project_name=_sanitize_project_name(project_name),
            output_dir=str(out_dir.resolve()).replace("\\", "/"),
            input_dir=str(src_dir.resolve()).replace("\\", "/"),
            have_dot=have_dot,
        ),
        encoding="utf-8",
    )
    try:
        is_windows = platform.system() == "Windows"
        result = subprocess.run(
            ["doxygen", "Doxyfile"],
            capture_output=True,
            text=True,
            timeout=120,
            cwd=str(base),
            shell=is_windows,
        )
        if result.returncode != 0:
            logger.error("Doxygen exited %d: %s", result.returncode,
                         (result.stderr or result.stdout or "")[:200])
            return False
        return True
    except subprocess.TimeoutExpired:
        logger.error("Doxygen timed out.")
        return False
    except Exception as exc:
        logger.error("Doxygen subprocess error: %s", exc)
        return False


def _zip_html(html_dir: Path) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for f in sorted(html_dir.rglob("*")):
            if f.is_file():
                zf.write(f, f.relative_to(html_dir))
    return buf.getvalue()


MAX_ENRICHMENT_CHARS_PER_BATCH = 60_000


def build_enrichment_map(xml_dir: Path) -> dict[str, str]:
    if not xml_dir or not xml_dir.exists():
        return {}
    index_xml = xml_dir / "index.xml"
    if not index_xml.exists():
        return {}
    try:
        index_root = ET.parse(index_xml).getroot()
    except ET.ParseError as exc:
        logger.warning("Could not parse Doxygen index.xml: %s", exc)
        return {}

    blocks_by_file: dict[str, list[str]] = defaultdict(list)

    for compound in index_root.findall("compound"):
        kind = compound.get("kind", "")
        if kind not in ("file", "struct", "class", "namespace"):
            continue
        compound_file = xml_dir / f"{compound.get('refid', '')}.xml"
        if not compound_file.exists():
            continue
        try:
            root = ET.parse(compound_file).getroot()
        except ET.ParseError:
            continue

        for compdef in root.findall(".//compounddef"):
            cname = compdef.findtext("compoundname", "")
            ckind = compdef.get("kind", "")
            if ckind == "file":
                owner_stem = Path(cname).stem.lower()
            else:
                loc = compdef.find("location")
                loc_file = loc.get("file") if loc is not None else ""
                owner_stem = Path(loc_file).stem.lower() if loc_file else cname.lower()

            lines: list[str] = [f"\n--- {ckind.upper()}: {cname} ---"]
            for inc in compdef.findall("includes"):
                lines.append(f"  #include <{inc.text}>")
            for member in compdef.findall(".//memberdef"):
                mkind = member.get("kind", "")
                mname = member.findtext("name", "")
                if mkind == "function":
                    ret    = (member.findtext("type") or "").strip()
                    brief  = (member.findtext("briefdescription/para") or "").strip()
                    params = ["".join(p.itertext()).strip() for p in member.findall("param")]
                    sig    = f"  FUNC  {ret} {mname}({', '.join(params)})"
                    if brief:
                        sig += f"  // {brief[:80]}"
                    lines.append(sig)
                    calls   = [r.text for r in member.findall("references") if r.text]
                    callers = [r.text for r in member.findall("referencedby") if r.text]
                    if calls:
                        lines.append(f"         calls: {', '.join(calls[:8])}")
                    if callers:
                        lines.append(f"         called-by: {', '.join(callers[:8])}")
                elif mkind in ("typedef", "enum", "variable", "define"):
                    brief = (member.findtext("briefdescription/para") or "").strip()
                    entry = f"  {mkind.upper():10s} {mname}"
                    if brief:
                        entry += f"  // {brief[:60]}"
                    lines.append(entry)
            if len(lines) > 1:
                blocks_by_file[owner_stem].append("\n".join(lines))

    return {stem: "\n".join(blocks) for stem, blocks in blocks_by_file.items()}


def get_enrichment_for_files(enrichment_map: dict[str, str], file_names: list) -> str:
    if not enrichment_map or not file_names:
        return ""
    seen: set[str] = set()
    blocks: list[str] = []
    for fname in file_names:
        stem = Path(fname).stem.lower()
        if stem in seen:
            continue
        block = enrichment_map.get(stem)
        if block:
            blocks.append(block)
            seen.add(stem)
    if not blocks:
        return ""
    body = "\n".join(blocks)
    if len(body) > MAX_ENRICHMENT_CHARS_PER_BATCH:
        body = body[:MAX_ENRICHMENT_CHARS_PER_BATCH] + "\n/* ... enrichment truncated ... */"
    return (
        "\n" + "=" * 70 + "\n"
        "// DOXYGEN SYMBOL SUMMARY  (pre-analysed — use for Pass 1 enrichment)\n"
        + "=" * 70 + "\n"
        + body + "\n"
        + "// END DOXYGEN SYMBOL SUMMARY\n"
        + "=" * 70
    )


def _find_cycle_edges(edges: set) -> tuple:
    """Tarjan's strongly-connected-components algorithm over the dependency
    edges. Using SCCs (rather than just flagging direct A<->B pairs) means
    longer cycles (A->B->C->A) get caught too, not just two-node loops.
    Returns (cycle_edges, cycle_nodes): an edge is a cycle edge iff both
    endpoints land in the same non-trivial (size > 1) SCC."""
    adj: dict = defaultdict(list)
    nodes: set = set()
    for u, v in edges:
        adj[u].append(v)
        nodes.add(u)
        nodes.add(v)

    index_counter = [0]
    stack: list = []
    on_stack: set = set()
    indices: dict = {}
    lowlink: dict = {}
    sccs: list = []

    def strongconnect(v):
        indices[v] = index_counter[0]
        lowlink[v] = index_counter[0]
        index_counter[0] += 1
        stack.append(v)
        on_stack.add(v)
        for w in adj.get(v, []):
            if w not in indices:
                strongconnect(w)
                lowlink[v] = min(lowlink[v], lowlink[w])
            elif w in on_stack:
                lowlink[v] = min(lowlink[v], indices[w])
        if lowlink[v] == indices[v]:
            component = []
            while True:
                w = stack.pop()
                on_stack.discard(w)
                component.append(w)
                if w == v:
                    break
            sccs.append(component)

    for n in nodes:
        if n not in indices:
            strongconnect(n)

    cycle_nodes: set = set()
    for comp in sccs:
        if len(comp) > 1:
            cycle_nodes.update(comp)

    cycle_edges = {(u, v) for (u, v) in edges if u in cycle_nodes and v in cycle_nodes}
    return cycle_edges, cycle_nodes


IMPL_EXTENSIONS = {".c", ".cpp", ".cc", ".cxx"}

def compute_module_stems(sources: dict) -> set:
    """The set of 'module' identities for a source tree: implementation file
    stems (.c/.cpp/...) when any exist, else every file stem (header-only
    upload). Exposed so app.py can compute the exact same stems used inside
    extract_module_dep_graph_mmd, to build a click_links map that lines up
    with the graph's node ids."""
    project_stems: set = set()
    impl_stems:    set = set()
    for display_name in sources:
        p    = Path(display_name)
        stem = p.stem.lower()
        project_stems.add(stem)
        if p.suffix.lower() in IMPL_EXTENSIONS:
            impl_stems.add(stem)
    return impl_stems if impl_stems else project_stems

def resolve_module_alias(stem: str, module_stems: set) -> str:
    """Map an off-by-one-letter header stem onto its implementation module,
    e.g. 'task' (from task.h) -> 'tasks' (from tasks.c). Only applies when
    the stem itself isn't already a recognised module and exactly one
    plural/singular variant is."""
    if stem in module_stems:
        return stem
    plural = f"{stem}s"
    if plural in module_stems:
        return plural
    if stem.endswith("s") and stem[:-1] in module_stems:
        return stem[:-1]
    return stem


# ── Module dependency graph ────────────────────────────────────────────────────

def extract_module_dep_graph_mmd(
    xml_dir: Path, sources: dict[str, str], click_links: dict = None
) -> str:
    """
    Build a Mermaid graph LR from Doxygen XML #include data.

    Key design decisions that fix the duplicate-node / self-loop bugs:

    1.  Nodes are keyed by STEM ONLY (lowercase filename without extension).
        We never use the directory component as part of the node identity —
        FreeRTOS keeps everything flat, and mixing path-based keys with
        stem-only include names is what caused the duplicate columns.

    2.  The "known project stems" set is built from the uploaded `sources`
        dict, not from whatever path Doxygen happens to record.  This is the
        authoritative list of files the user cares about.

    3.  An edge A → B is only drawn when:
          - B's stem is in the known project stems
          - A's stem != B's stem   (eliminates self-loops)
          - the edge hasn't been drawn yet  (deduplication)

    4.  Only nodes that actually appear in an edge (as source OR target) are
        rendered, plus any isolated project node that has no edges.
        This removes phantom nodes that Doxygen sometimes generates for
        system headers.

    5.  Header/impl stem mismatches (e.g. FreeRTOS's task.h vs tasks.c) are
        resolved to a single module via _resolve_module_alias, so a header
        with an irregular stem doesn't create a duplicate node or silently
        drop edges that point at it.

    6.  Cycles (mutual/circular dependencies) are detected via Tarjan's SCC
        algorithm and rendered in red — both the participating nodes and the
        edges between them — so a real circular dependency stands out.

    7.  If click_links is given ({module_stem: url_or_path}), each matching
        node gets a Mermaid `click` directive linking to that URL. This
        renders as a real <a href> around the node shape in the exported
        SVG, so it stays clickable even as a static image — no JS runtime
        needed. The caller decides what a node links to (e.g. that module's
        AI-generated report) — this function has no opinion on the target.
    """
    if not xml_dir or not xml_dir.exists():
        return ""

    # ── Build module stem set from uploaded sources ────────────────────────────
    #
    # A "module" is identified by its stem (e.g. "queue").
    # Both queue.c and queue.h belong to module "queue".
    #
    # module_stems = impl file stems (.c/.cpp) when present.
    # If only headers are uploaded, every stem is treated as a module.
    #
    # Cross-module edges live in HEADER files:
    #   queue.c  includes queue.h  → owner=queue, dst=queue → SELF, skip
    #   queue.h  includes list.h   → owner=queue, dst=list  → EDGE queue→list ✓
    # Parsing both .c and .h compounds and attributing each to its stem
    # means header-carried includes are correctly attributed to the module.

    IMPL_EXT = IMPL_EXTENSIONS

    project_stems: set[str] = set()
    for display_name in sources:
        project_stems.add(Path(display_name).stem.lower())

    module_stems = compute_module_stems(sources)

    def _resolve_module_alias(stem: str) -> str:
        return resolve_module_alias(stem, module_stems)

    # ── Parse Doxygen XML ──────────────────────────────────────────────────────
    index_xml = xml_dir / "index.xml"
    if not index_xml.exists():
        return ""
    try:
        index_root = ET.parse(index_xml).getroot()
    except ET.ParseError:
        return ""

    edges:           set[tuple[str, str]] = set()
    confirmed_stems: set[str]             = set()

    for compound in index_root.findall("compound[@kind='file']"):
        refid         = compound.get("refid", "")
        compound_file = xml_dir / f"{refid}.xml"
        if not compound_file.exists():
            continue
        try:
            root = ET.parse(compound_file).getroot()
        except ET.ParseError:
            continue

        for compdef in root.findall(".//compounddef[@kind='file']"):
            loc       = compdef.find("location")
            loc_file  = (loc.get("file") if loc is not None else "") or ""
            cname     = compdef.findtext("compoundname", "")
            raw_name  = loc_file if loc_file else cname
            file_stem = Path(raw_name).stem.lower()

            # Skip files not in the uploaded project
            if file_stem not in project_stems:
                continue

            # owner_stem is the MODULE this file belongs to.
            # queue.h and queue.c both have owner_stem = "queue".
            # task.h resolves onto "tasks" via _resolve_module_alias so it
            # doesn't create a separate node from tasks.c's module.
            owner_stem = _resolve_module_alias(file_stem)

            if owner_stem in module_stems:
                confirmed_stems.add(owner_stem)

            for inc in compdef.findall("includes"):
                inc_text = (inc.text or "").strip()
                if not inc_text:
                    continue
                dst_stem = _resolve_module_alias(Path(inc_text).stem.lower())

                # Only draw edges to other modules, never to self.
                # This correctly skips queue.c→queue.h (same module)
                # while keeping queue.h→list.h (cross-module).
                if dst_stem not in module_stems or dst_stem == owner_stem:
                    continue

                edges.add((owner_stem, dst_stem))

    if not edges and not confirmed_stems:
        return ""

    # ── Collect all nodes that appear in edges ─────────────────────────────────
    edge_nodes: set[str] = set()
    for src, dst in edges:
        edge_nodes.add(src)
        edge_nodes.add(dst)

    # Also include isolated project stems (files with no includes / not included)
    all_nodes = edge_nodes | confirmed_stems
    if not all_nodes:
        return ""

    # ── Emit Mermaid ───────────────────────────────────────────────────────────
    ordered = sorted(all_nodes)
    # Give each stem a safe Mermaid node ID
    node_id = {stem: f"n{i}" for i, stem in enumerate(ordered)}

    cycle_edges, cycle_nodes = _find_cycle_edges(edges)

    lines = ["graph LR"]
    for stem in ordered:
        lines.append(f'    {node_id[stem]}["{stem}"]')

    sorted_edges = sorted(edges)
    for src, dst in sorted_edges:
        lines.append(f"    {node_id[src]} --> {node_id[dst]}")

    # Clickable nodes → whatever the caller wants each module to link to
    # (e.g. that module's AI-generated report), opened in a new tab.
    if click_links:
        for stem in ordered:
            target = click_links.get(stem)
            if not target:
                continue
            tooltip = f"Open {stem} documentation".replace('"', "'")
            lines.append(f'    click {node_id[stem]} "{target}" "{tooltip}" _blank')

    # Cycle highlighting — nodes AND the edges between them turn red so a
    # circular dependency is unmistakable at a glance.
    if cycle_edges:
        lines.append("    classDef cycleNode fill:#fee2e2,stroke:#dc2626,stroke-width:2.5px,color:#7f1d1d;")
        cycle_node_ids = ",".join(node_id[s] for s in ordered if s in cycle_nodes)
        if cycle_node_ids:
            lines.append(f"    class {cycle_node_ids} cycleNode")
        for idx, (src, dst) in enumerate(sorted_edges):
            if (src, dst) in cycle_edges:
                lines.append(f"    linkStyle {idx} stroke:#dc2626,stroke-width:2.5px")

    mmd = "\n".join(lines)
    logger.info(
        "Module dep graph: %d node(s), %d edge(s), %d cycle edge(s).",
        len(all_nodes), len(edges), len(cycle_edges),
    )
    return mmd


# ── Public entry-point ─────────────────────────────────────────────────────────

def run_doxygen_and_enrich(
    sources: dict[str, str],
    project_name: str,
    work_dir: Path,
) -> tuple:
    if not doxygen_available():
        logger.info("Doxygen not on PATH — skipping enrichment.")
        return {}, b"", None

    work_dir.mkdir(parents=True, exist_ok=True)
    src_dir = work_dir / "src"
    out_dir = work_dir / "doxygen_out"
    src_dir.mkdir(exist_ok=True)
    out_dir.mkdir(exist_ok=True)

    _write_sources(sources, src_dir)

    success = _run_doxygen_subprocess(work_dir, project_name, src_dir, out_dir)
    if not success:
        return {}, b"", None

    xml_dir  = out_dir / "xml"
    html_dir = out_dir / "html"

    enrichment_map = build_enrichment_map(xml_dir)
    if enrichment_map:
        total_chars = sum(len(v) for v in enrichment_map.values())
        logger.info(
            "Doxygen enrichment ready: %d file(s), %d chars total.",
            len(enrichment_map), total_chars,
        )
    else:
        logger.warning("Doxygen ran but XML produced no enrichment data.")

    html_zip = b""
    if html_dir.exists():
        html_zip = _zip_html(html_dir)
        logger.info("Doxygen HTML zipped: %d KB", len(html_zip) // 1024)

    return enrichment_map, html_zip, (xml_dir if xml_dir.exists() else None)