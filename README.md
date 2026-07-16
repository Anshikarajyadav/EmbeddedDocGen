# EmbeddedDocGen

Generates architecture/design-review documentation for embedded C/C++ codebases. Upload source files (or a zip), get back a full report — module overview, object lifecycle, state machine diagrams, call graphs, dependency maps, API reference — as PDF or Word.

Stack: Streamlit, Google Vertex AI (Gemini), Doxygen, Mermaid, WeasyPrint. Graphviz is optional, only needed for call-graph rendering.

## How it works

1. Source files are ingested (individually or from a zip), with secrets scrubbed automatically before anything leaves the machine — API keys, private keys, tokens, etc.
2. Doxygen does structural parsing, Gemini does semantic analysis, across a few passes:
   - Pass 1 extracts architecture into JSON — functions, structs, modules, state machines. The prompt has explicit guardrails against two extraction mistakes: a variable compared to its own value before reassignment (self-comparison guard), and a variable set once then overwritten again unconditionally later in the same function (easy to misread as a resting state when it's actually transient).
   - A verification pass checks every state machine transition against the source before it's trusted.
   - Pass 2 writes the narrative doc from that JSON.
   - Pass 3 generates the Mermaid diagrams.
3. Diagrams render via `mmdc` using the ELK layout engine rather than Mermaid's default `dagre` — dagre can't separate labels properly on states with transitions going both directions.
4. Output is assembled as PDF (WeasyPrint) or DOCX (python-docx).

`test_fsm_traps.c` plus its answer key are included as a regression test — run it through the pipeline whenever the Gemini prompts change, to confirm both extraction traps above are still caught correctly.

## Layout

```
EmbeddedDocGen/
  app/
    app.py
    .streamlit/
    modules/
      file_ingestion.py
      gemini_client.py
      mermaid_renderer.py
      doxygen_runner.py
      pdf_generator.py
    generated/          # output folder, created automatically
  requirements.txt
  Launch.bat
```

The portable build additionally carries its own `python/` and `tools/` folders — a fully self-contained runtime. These aren't in the repo (see `.gitignore` — too large for git). Build them separately following **[PORTABLE_BUILD_GUIDE.md](PORTABLE_BUILD_GUIDE.md)**.

## Prerequisites (dev use)

- Python 3.12.x
- GCP project with Vertex AI enabled, `Vertex AI User` role
- Doxygen on PATH
- Node + `@mermaid-js/mermaid-cli` + `@mermaid-js/layout-elk`
- GTK3 runtime on Windows (WeasyPrint needs it for PDF export)

## Dev setup

```bash
git clone <this-repo-url>
cd EmbeddedDocGen

python -m venv .venv
.venv\Scripts\activate      # Windows
source .venv/bin/activate   # macOS/Linux

pip install -r requirements.txt
npm install -g @mermaid-js/mermaid-cli
npm install -g @mermaid-js/layout-elk

gcloud auth application-default login
```

Run:
```bash
streamlit run app/app.py
```
(entry point is inside `app/`, not the repo root)

## Portable Windows build

Self-contained folder with Python, Node, Doxygen, GTK3, and a bundled headless Chromium all included — no per-machine installs needed except the Google Cloud SDK. `Launch.bat` checks dependencies and handles Google Cloud login automatically.

Build steps are in **[PORTABLE_BUILD_GUIDE.md](PORTABLE_BUILD_GUIDE.md)** — follow it in order.

Expect the finished folder to be roughly 1.4-1.5GB (bundled Chromium ~300-400MB, rest is the Python/GCP dependency tree). Distribute via network drive or company Drive/SharePoint — too large for email, and git rejects files over 100MB (several bundled files exceed that).

## Config

- GCP project is set in `app/modules/gemini_client.py` (`PROJECT = "..."`) — same project for every user.
- Auth uses ADC. Each user installs the Cloud SDK and runs `gcloud auth application-default login` once. `Launch.bat` checks validity on every launch and triggers login automatically if credentials are missing or expired.
- If your org's Workspace session-control policy forces frequent reauth, a service account key is the alternative — set `GOOGLE_APPLICATION_CREDENTIALS` to the key file, it takes priority over personal ADC automatically.
- Confirm with your org's cloud/IT team that the GCP project is properly provisioned under the company (not a personal account), and check what data retention terms apply, before putting confidential code through this.

## Known constraints

- `requirements.txt` is version-pinned — don't loosen the pins without re-testing. Unpinned resolves can pull incompatible versions (e.g. `google-genai` vs. the `websockets` version `streamlit` needs).
- `app/app.py`'s `OUTPUT_DIR` must be `Path(__file__).resolve().parent / "generated"`, not a bare relative path — otherwise it resolves against whatever the current working directory happens to be at launch time.
- GTK3 DLL directory is registered explicitly in `app.py` via `os.add_dll_directory()`, not left to WeasyPrint's own `WEASYPRINT_DLL_DIRECTORIES` env var — that mechanism silently swallows failures, so registering it in code is the only way to see real errors if it doesn't work.
- ELK layout (`@mermaid-js/layout-elk`) is required alongside `mermaid-cli` for correct diagram rendering — without it, reciprocal-edge transitions get overlapping labels.
- Puppeteer (used internally by `mmdc`) must have its Chromium cache redirected into the portable folder at install time (`PUPPETEER_CACHE_DIR`) — by default it caches in the Windows user profile, outside the project folder, which breaks diagram rendering on any machine other than the one it was installed on.
- The state machine extraction prompts in `gemini_client.py` have two rules for catching self-comparison guards and unconditional-reassignment-after-a-conditional. If these prompts are rewritten, re-validate against `test_fsm_traps.c` before trusting output on real code.

## License

Internal / proprietary.