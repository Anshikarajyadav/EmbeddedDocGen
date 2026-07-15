import json
import logging
import shutil
import subprocess
import textwrap
from pathlib import Path

logger = logging.getLogger(__name__)

DIAGRAM_NAMES = ("workflow", "callgraph", "dependency", "state_machine")

DIAGRAM_LABELS = {
    "workflow":      "System Workflow",
    "callgraph":     "Call Graph",
    "dependency":    "Dependency Map",
    "state_machine": "State Machine",
}

def _portable_mmdc_candidates() -> list[Path]:
    project_root = Path(__file__).resolve().parents[2]
    return [
        project_root / "tools" / "mmdc" / "node_modules" / ".bin" / "mmdc.cmd",
    ]

def _resolve_mmdc() -> str | None:
    found = shutil.which("mmdc")
    if found:
        return found
    for candidate in _portable_mmdc_candidates():
        if candidate.exists():
            return str(candidate)
    return None

MMDC_PATH = _resolve_mmdc()

def mmdc_available() -> bool:
    return MMDC_PATH is not None

PLACEHOLDER_MARKER = "NO_DIAGRAM_SOURCE"

MERMAID_CONFIG = {
    # --- Layout engine ---
    # Switched from Mermaid's default "dagre" layout to "elk" (Eclipse Layout
    # Kernel). Dagre places edge labels at a naive path-midpoint, so for any
    # pair of states with transitions in BOTH directions (e.g. IDLE <->
    # STATE_ASSIGNMENT_PHASE), the "forward" and "backward" edge labels land almost
    # on top of each other regardless of nodeSpacing/rankSpacing — spacing
    # only pushes nodes apart, it doesn't force the two edges' curves (and
    # therefore their labels) apart. ELK does proper edge routing and label
    # placement and handles this case correctly.
    #
    # NOTE: this requires the @mermaid-js/layout-elk package to be installed
    # alongside mermaid-cli (see setup steps). If it's missing, mmdc will
    # fail with "Unknown layout algorithm: elk" — check logs for that if
    # renders start failing after this change.
    "layout": "elk",
    "elk": {
        # Keep reciprocal edges as visually distinct curves instead of
        # letting ELK fuse shared path segments together.
        "mergeEdges": False,
        "nodePlacementStrategy": "NETWORK_SIMPLEX",
    },

    "theme": "base",
    "htmlLabels": False,
    # "loose" is required for Mermaid's `click node "url" ...` directives to
    # render as real clickable <a> links in the exported SVG. The default
    # ("strict") silently drops click/link interactivity.
    "securityLevel": "loose",
    # Extra breathing room for stateDiagram-v2 specifically. Originally tuned
    # for the dagre layout's node spacing; kept here as a reasonable baseline
    # since ELK still respects general spacing hints even though it no
    # longer needs to lean on them alone to separate reciprocal edges.
    "state": {
        "nodeSpacing": 160,
        "rankSpacing": 260,
    },
    "themeVariables": {
        "primaryColor":        "#dbeafe",
        "primaryTextColor":    "#1e293b",
        "primaryBorderColor":  "#1d4ed8",
        "lineColor":           "#334155",
        "secondaryColor":      "#f1f5f9",
        "tertiaryColor":       "#ffffff",
        "edgeLabelBackground": "#f8fafc",
        "clusterBkg":          "#eff6ff",
        "titleColor":          "#0f172a",
        "nodeTextColor":       "#1e293b",
        "fontFamily":          "Arial, Helvetica, sans-serif",
        "fontSize":            "13px",
        "textColor":           "#1e293b",
        "stateBkg":            "#dbeafe",
        "labelBoxBkgColor":    "#dbeafe",
        "labelBoxBorderColor": "#1d4ed8",
        "labelTextColor":      "#1e293b",
    }
}

def _placeholder_svg(name: str, reason: str) -> str:
    label = DIAGRAM_LABELS.get(name, name)
    wrapped = textwrap.fill(reason, 60)
    lines = wrapped.split("\n")
    text_els = "".join(
        f'<text x="400" y="{160 + i * 22}" font-size="13" fill="#94a3b8"'
        f' text-anchor="middle">{line}</text>'
        for i, line in enumerate(lines)
    )
    return (
        f'<!-- {PLACEHOLDER_MARKER} -->\n'
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 800 300" width="800" height="300">'
        f'<rect width="800" height="300" rx="12" fill="#f8fafc" stroke="#cbd5e1" stroke-width="1.5"/>'
        f'<text x="400" y="80" font-family="monospace" font-size="18" font-weight="bold" '
        f'fill="#0f172a" text-anchor="middle">{label}</text>'
        f'<text x="400" y="120" font-size="14" fill="#64748b" text-anchor="middle">'
        f'Diagram could not be rendered</text>'
        f'{text_els}'
        f'</svg>'
    )

def _write_config(output_dir: Path) -> Path:
    config_path = output_dir / "mermaid_config.json"
    config_path.write_text(json.dumps(MERMAID_CONFIG, indent=2), encoding="utf-8")
    logger.debug("Wrote mermaid config: %s", config_path)
    return config_path

def write_mmd_files(diagrams: dict, output_dir: Path) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    paths = {}
    for name in DIAGRAM_NAMES:
        src = diagrams.get(name, "").strip()
        p = output_dir / f"{name}.mmd"
        p.write_text(src, encoding="utf-8")
        paths[name] = p
        if src:
            logger.debug("Written %s (%d chars)", p, len(src))
        else:
            logger.info("Empty source for '%s' — will skip rendering.", name)
    return paths

def _run_mmdc(mmd_path: Path, out_path: Path, config_path: Path):
    if not MMDC_PATH:
        return False, "Mermaid CLI (mmdc) not found on PATH or known install locations"

    cmd = [
        MMDC_PATH,
        "-i", str(mmd_path),
        "-o", str(out_path),
        # Puppeteer viewport size. mermaid.js itself sizes the actual SVG
        # viewBox to fit the real rendered content regardless of this value,
        # but a cramped viewport risks degenerate text-measurement/layout
        # for very long single-line labels — now that state names, DO/
        # ENTRY/EXIT actions, and transition conditions are never
        # truncated, some of these lines can be 100+ characters. Generous
        # headroom here costs nothing (final SVG is still fitted to
        # content) and removes that risk.
        "-w", "5200",
        "-H", "3200",
        "-b", "white",
        "-c", str(config_path),
        "--quiet",
    ]
    try:
        result = subprocess.run(
            cmd, capture_output=True, text=True, timeout=60, shell=True,
        )
        if result.returncode != 0:
            err = (result.stderr or result.stdout or "unknown error").strip()
            return False, f"mmdc error: {err[:120]}"
        if not out_path.exists() or out_path.stat().st_size < 100:
            return False, "mmdc produced no output"
        return True, ""
    except subprocess.TimeoutExpired:
        return False, "Render timed out after 60s"
    except Exception as exc:
        return False, str(exc)[:120]

def render_diagrams(mmd_paths: dict, output_dir: Path) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    config_path = _write_config(output_dir)
    svg_paths = {}
    for name, mmd_path in mmd_paths.items():
        svg_path = output_dir / f"{name}.svg"
        svg_paths[name] = _render_with_mmdc(name, mmd_path, svg_path, config_path)
    return svg_paths

def _render_with_mmdc(
    name: str, mmd_path: Path, svg_path: Path, config_path: Path
) -> Path:
    src = mmd_path.read_text(encoding="utf-8").strip()
    if not src:
        logger.info("Skipping '%s' — diagram source is empty.", name)
        svg_path.write_text(
            _placeholder_svg(name, "No evidence found in source code"), encoding="utf-8"
        )
        return svg_path

    ok, err = _run_mmdc(mmd_path, svg_path, config_path)
    if not ok:
        logger.error("mmdc failed for %s: %s", name, err)
        return _write_placeholder(name, svg_path, err)

    logger.info("Rendered %s.svg (%d bytes)", name, svg_path.stat().st_size)
    return svg_path

def _write_placeholder(name: str, svg_path: Path, reason: str) -> Path:
    svg_path.write_text(_placeholder_svg(name, reason), encoding="utf-8")
    logger.warning("Placeholder written for '%s': %s", name, reason)
    return svg_path

def render_diagrams_png(mmd_paths: dict, output_dir: Path) -> dict:
    output_dir.mkdir(parents=True, exist_ok=True)
    config_path = output_dir / "mermaid_config.json"
    if not config_path.exists():
        config_path = _write_config(output_dir)

    png_paths: dict = {}
    for name, mmd_path in mmd_paths.items():
        src = mmd_path.read_text(encoding="utf-8").strip()
        if not src:
            png_paths[name] = None
            continue

        png_path = output_dir / f"{name}.png"
        ok, err = _run_mmdc(mmd_path, png_path, config_path)
        if not ok:
            logger.warning("PNG render failed for '%s' (skipping in DOCX): %s", name, err)
            png_paths[name] = None
        else:
            logger.info("Rendered %s.png (%d bytes) for DOCX embedding", name, png_path.stat().st_size)
            png_paths[name] = png_path
    return png_paths

def load_svg(svg_path: Path) -> str:
    try:
        return svg_path.read_text(encoding="utf-8")
    except Exception as exc:
        logger.warning("Could not read %s: %s", svg_path, exc)
        return _placeholder_svg(svg_path.stem, str(exc))