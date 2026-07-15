# EmbeddedDocGen

AI-assisted architecture and design-review documentation generator for embedded C/C++ codebases. Upload source files (or a `.zip`), and it produces a full architecture review document — module overviews, object lifecycle, state machine diagrams, function call graphs, dependency maps, and a complete API reference — as a downloadable PDF or Word document.

Built on Streamlit, Google Vertex AI (Gemini), Doxygen, Graphviz, and Mermaid.

---

## What it does

1. **Ingests** `.c`/`.cpp`/`.h` files, individually or bundled in a `.zip`, with automatic secret-scrubbing (API keys, private keys, tokens) before anything is sent externally.
2. **Analyzes** the source via Doxygen (structural parsing) and Gemini (semantic analysis) in a two-pass pipeline:
   - **Pass 1** extracts architecture as strict JSON — functions, structs, modules, and finite state machines — with explicit safeguards against common static-analysis mistakes (self-comparison guards, unconditional reassignment after a conditional block).
   - A dedicated **verification pass** fact-checks every extracted state machine transition directly against the source before it's trusted.
   - **Pass 2** generates the narrative documentation from that verified JSON.
   - **Pass 3** generates Mermaid diagrams (workflow, call graph, dependency map, state machine) from the same JSON.
3. **Renders** diagrams via `mmdc` (Mermaid CLI) using the ELK layout engine, chosen specifically because it handles reciprocal-edge label placement (states with transitions in both directions) far better than Mermaid's default `dagre` layout.
4. **Assembles** the final document as PDF (via WeasyPrint) or DOCX (via `python-docx`), with diagrams embedded as images.

---

## Project structure

```
EmbeddedDocGen/
  app.py                    # Streamlit entry point
  modules/
    file_ingestion.py       # Upload handling, zip extraction, secret scrubbing
    gemini_client.py        # 3-pass Gemini pipeline (extract -> verify -> document/diagram)
    mermaid_renderer.py     # mmdc invocation, ELK layout config, SVG/PNG rendering
    doxygen_runner.py       # Doxygen subprocess wrapper
    pdf_generator.py        # WeasyPrint PDF assembly
  requirements.txt
```

The portable distribution additionally bundles a self-contained runtime (embeddable Python, Doxygen, Graphviz, Node + mmdc, GTK3) — see **Portable Windows Distribution** below. That runtime is **not** part of this repository; it's built and distributed separately.

---

## Prerequisites

- Python 3.12+ (developed and tested against 3.12.6)
- A Google Cloud project with Vertex AI enabled, and a user or service account with the `Vertex AI User` role
- [Doxygen](https://www.doxygen.nl/) and [Graphviz](https://graphviz.org/) on `PATH`
- [Node.js](https://nodejs.org/) with [`@mermaid-js/mermaid-cli`](https://github.com/mermaid-js/mermaid-cli) and [`@mermaid-js/layout-elk`](https://www.npmjs.com/package/@mermaid-js/layout-elk) installed
- GTK3 runtime (Windows only — required by WeasyPrint for PDF rendering)

---

## Developer setup (local, non-portable)

```bash
git clone <this-repo-url>
cd EmbeddedDocGen

python -m venv .venv
# Windows:
.venv\Scripts\activate
# macOS/Linux:
source .venv/bin/activate

pip install -r requirements.txt

npm install -g @mermaid-js/mermaid-cli
npm install -g @mermaid-js/layout-elk

gcloud auth application-default login
```

Then run:
```bash
streamlit run app/app.py
```

---

## Portable Windows distribution

For environments where installing Python/Node/Doxygen/Graphviz/GTK3 individually on every machine isn't practical, this project also ships as a fully self-contained folder — embeddable Python, all tools, and a `Launch.bat` that checks dependencies, auto-triggers Google Cloud login when credentials are missing or expired, and starts the app in one double-click.

That runtime bundle is large (roughly 1GB, mostly the bundled Chromium `mmdc` needs for rendering) and isn't tracked in this repository — see `.gitignore`. It's built once from this source and distributed as a zip via file share, not git. If you're setting up a new build of the portable bundle from scratch, budget real time for it — assembling the embeddable Python environment correctly, verifying its integrity, and getting the tool PATH wiring right the first time took considerable trial and error; treat that as a from-scratch build process, not a quick copy-paste.

---

## Configuration

- **Google Cloud project**: set in `modules/gemini_client.py` (`PROJECT = "..."`). This should be the same GCP project for every user of this deployment.
- **Authentication**: uses Application Default Credentials (ADC). Each user runs `gcloud auth application-default login` once; `Launch.bat` (portable build) checks validity on every launch and re-triggers login automatically if credentials have expired or are missing — no manual command needed.
- For teams wanting to avoid personal-login session-expiry entirely, a service account key can be substituted — set `GOOGLE_APPLICATION_CREDENTIALS` to point at the key file, which `google-genai`/`google-auth` will prefer automatically over personal ADC.

---

## Known constraints

- `requirements.txt` is version-pinned. Do not loosen the pins without re-testing — an unpinned resolve previously produced a real dependency conflict (`google-genai` backtracking into versions incompatible with the `streamlit`-required `websockets` version).
- Diagram rendering requires the ELK layout package (`@mermaid-js/layout-elk`) alongside `mermaid-cli` — without it, reciprocal-edge diagrams (states with transitions in both directions) will have overlapping labels.
- `mermaid_renderer.py`'s Mermaid CLI path resolution checks `PATH` first, then falls back to a path relative to the project root assuming a `tools/mmdc/node_modules/.bin/mmdc.cmd` layout (portable build only) — adjust `_portable_mmdc_candidates()` if your folder layout differs.

---

## License

Internal / proprietary — see project owner for usage terms.