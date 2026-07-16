# Portable Windows Build Guide

Step-by-step build process for the self-contained `EmbeddedDocGen` folder. Follow in order. Each step has a check — confirm it before moving to the next step.

---

## Step 1 — Folders

```powershell
mkdir EmbeddedDocGen
cd EmbeddedDocGen
mkdir app
mkdir app\modules
mkdir python
mkdir tools
mkdir tools\doxygen
mkdir tools\node
mkdir tools\mmdc
mkdir tools\gtk3
mkdir tools\gtk3\bin
```

Check: `dir` shows all folders above.

---

## Step 2 — Source code

Copy `app.py` into `EmbeddedDocGen\app\app.py`.
Copy all 5 files from `modules\` into `EmbeddedDocGen\app\modules\`.
Copy `requirements.txt` into `EmbeddedDocGen\requirements.txt`.
Copy `.streamlit\` (if present) into `EmbeddedDocGen\app\.streamlit\`.

Check: `app\app.py` and `app\modules\gemini_client.py` exist.

---

## Step 3 — Google Cloud SDK

```powershell
winget install --id Google.CloudSDK
```

If winget isn't available: https://cloud.google.com/sdk/docs/install

Close and reopen PowerShell, then:
```powershell
gcloud --version
```
Should print version numbers.

```powershell
gcloud auth application-default login
```
Opens a browser — sign in with the account that has access to your GCP project.

---

## Step 4 — Check Python version

```powershell
.venv\Scripts\python.exe --version
```
Note the exact version (e.g. 3.12.6). Default to `3.12.6` if there's no existing venv to check. The embeddable Python downloaded next must match this major.minor version.

---

## Step 5 — Portable Python

1. https://www.python.org/downloads/release/python-3126/ (match the version to Step 4)
2. Download "Windows embeddable package (64-bit)" — the zip, not the installer
3. Verify the hash before extracting:
   ```powershell
   Get-FileHash "path\to\python-3.12.6-embed-amd64.zip" -Algorithm SHA256
   ```
   Compare against the hash on the download page. Redownload if it doesn't match.
4. Extract into `EmbeddedDocGen\python\`

Check: `python.exe` sits directly in that folder, alongside `python312._pth` and `python312.zip`.

---

## Step 6 — `._pth` file

Open `python312._pth` (matching your version) in Notepad. Replace contents with:

```
python312.zip
.
Lib\site-packages

# Uncomment to run site.main() automatically
import site
```

First line must match the actual zip filename in that folder.

---

## Step 7 — Verify stdlib integrity

```powershell
cd EmbeddedDocGen\python
.\python.exe -c "import collections.abc; print('Buffer:', hasattr(collections.abc, 'Buffer'))"
.\python.exe -c "import shutil, inspect; print('onexc:', 'onexc' in inspect.signature(shutil.rmtree).parameters)"
```

Both must print `True`. If either prints `False`, redo Step 5 with a fresh download.

---

## Step 8 — pip

```powershell
curl -o get-pip.py https://bootstrap.pypa.io/get-pip.py
.\python.exe get-pip.py --no-warn-script-location
```

If it fails with `Invalid version: '0.dev0'`:
1. Download the pip wheel manually from https://pypi.org/project/pip/24.0/#files, save into `EmbeddedDocGen\python\`
2. ```powershell
   Copy-Item "pip-24.0-py3-none-any.whl" "pip-24.0.zip"
   Expand-Archive -Path "pip-24.0.zip" -DestinationPath ".\Lib\site-packages" -Force
   Remove-Item "pip-24.0.zip", "pip-24.0-py3-none-any.whl"
   ```

Check: `.\python.exe -m pip --version` prints a version.

---

## Step 9 — Python dependencies

```powershell
$env:PYTHONNOUSERSITE = "1"
.\python.exe -m pip install -r ..\requirements.txt
```

Keep `requirements.txt`'s version pins as-is.

Check:
```powershell
.\python.exe -m pip show Pygments
```
`Location:` must point inside `python\Lib\site-packages`. If it points to `AppData\Roaming` instead:
```powershell
.\python.exe -m pip install -r ..\requirements.txt --force-reinstall --no-cache-dir
```

Check:
```powershell
.\python.exe -c "import streamlit, weasyprint, google.genai, pygments; print('all good')"
```

---

## Step 10 — Doxygen

Download the Windows zip (not installer) from https://www.doxygen.nl/download.html. Copy `doxygen.exe` into `EmbeddedDocGen\tools\doxygen\`.

Check: `tools\doxygen\doxygen.exe` exists.

---

## Step 11 — Node.js

1. https://nodejs.org/en/download → Windows zip, not installer
2. Extract into `EmbeddedDocGen\tools\node\`
3. If nested in a subfolder (e.g. `node-v24.18.0-win-x64\`), flatten it:
   ```powershell
   cd EmbeddedDocGen\tools\node
   Move-Item ".\node-v*-win-x64\*" "." -Force
   Remove-Item ".\node-v*-win-x64" -Recurse -Force
   ```

Check:
```powershell
.\node.exe --version
.\npm.cmd --version
```

---

## Step 12 — mmdc + ELK layout

```powershell
cd EmbeddedDocGen\tools\mmdc
$env:PUPPETEER_CACHE_DIR = "$PWD\.cache\puppeteer"
$env:PUPPETEER_CHROME_SKIP_DOWNLOAD = "true"
..\node\npm.cmd install @mermaid-js/mermaid-cli
..\node\npm.cmd install @mermaid-js/layout-elk
```

`PUPPETEER_CACHE_DIR` puts the downloaded browser inside this folder instead of the Windows user profile — required for the finished bundle to work on any machine other than this one. `PUPPETEER_CHROME_SKIP_DOWNLOAD` skips downloading full Chrome, since `mmdc` only needs `chrome-headless-shell`.

Check:
```powershell
Test-Path ".cache\puppeteer\chrome-headless-shell"
.\node_modules\.bin\mmdc.cmd --version
```

Render test:
```powershell
"stateDiagram-v2`n    [*] --> A`n    A --> B" | Out-File -Encoding utf8 test.mmd
.\node_modules\.bin\mmdc.cmd -i test.mmd -o test.svg -w 800 -H 600 -b white
```
`test.svg` should be created with no errors. Always use the full path `.\node_modules\.bin\mmdc.cmd` when testing, not a bare `mmdc.cmd` — a global install elsewhere on PATH can shadow it.

---

## Step 13 — GTK3 runtime

1. https://github.com/tschoonj/GTK-for-Windows-Runtime-Environment-Installer/releases — download and run
2. Skip adding it to system PATH when prompted
3. ```powershell
   Copy-Item "C:\Program Files\GTK3-Runtime Win64\bin\*" "EmbeddedDocGen\tools\gtk3\bin\" -Recurse -Force
   ```

Check for completeness:
```powershell
$fresh = (Get-ChildItem "C:\Program Files\GTK3-Runtime Win64\bin" -File).Name
$bundled = (Get-ChildItem "EmbeddedDocGen\tools\gtk3\bin" -File).Name
Compare-Object $fresh $bundled | Where-Object { $_.SideIndicator -eq "<=" }
```
Should print nothing. Any filenames listed mean an incomplete copy — redo it.

---

## Step 14 — Code changes

Open `app\app.py`.

**14a.** Change:
```python
OUTPUT_DIR = Path("generated")
```
to:
```python
OUTPUT_DIR = Path(__file__).resolve().parent / "generated"
```

**14b.** After `sys.path.insert(0, str(Path(__file__).parent))`, before any import of `pdf_generator`, add:
```python
if sys.platform == "win32" and hasattr(os, "add_dll_directory"):
    _gtk3_bin = Path(__file__).resolve().parent.parent / "tools" / "gtk3" / "bin"
    if _gtk3_bin.is_dir():
        try:
            os.add_dll_directory(str(_gtk3_bin))
            print(f"[INFO] Registered GTK3 DLL directory: {_gtk3_bin}")
        except OSError as _e:
            print(f"[WARN] Failed to register GTK3 DLL directory: {_e}")
```
Confirm `import os` exists near the top of the file.

Open `app\modules\mermaid_renderer.py`.

**14c.** In `MERMAID_CONFIG`, add:
```python
"layout": "elk",
"elk": {
    "mergeEdges": False,
    "nodePlacementStrategy": "NETWORK_SIMPLEX",
},
```

**14d.** Replace `_MMDC_FALLBACK_PATHS` and `_resolve_mmdc()` with:
```python
def _portable_mmdc_candidates() -> list[Path]:
    project_root = Path(__file__).resolve().parents[2]
    return [project_root / "tools" / "mmdc" / "node_modules" / ".bin" / "mmdc.cmd"]

def _resolve_mmdc() -> str | None:
    found = shutil.which("mmdc")
    if found:
        return found
    for candidate in _portable_mmdc_candidates():
        if candidate.exists():
            return str(candidate)
    return None
```

No changes needed in `gemini_client.py`, `doxygen_runner.py`, `file_ingestion.py`, or `pdf_generator.py`.

---

## Step 15 — Launch.bat

Create `EmbeddedDocGen\Launch.bat`:

```bat
@echo off
setlocal enabledelayedexpansion
set "ROOT=%~dp0"

echo ============================================
echo   EmbeddedDocGen - Starting up
echo ============================================
echo.

if not exist "%ROOT%python\python.exe" (
    echo [ERROR] python\python.exe not found.
    goto :fail
)

if not exist "%ROOT%tools\doxygen\doxygen.exe" (
    echo [WARNING] Doxygen not found - call graphs and function analysis will be disabled.
)

if not exist "%ROOT%tools\node\node.exe" (
    echo [ERROR] Node.js not found in tools\node\
    goto :fail
)

if not exist "%ROOT%tools\mmdc\node_modules\.bin\mmdc.cmd" (
    echo [ERROR] mermaid-cli not found. See PORTABLE_BUILD_GUIDE.md step 12.
    goto :fail
)

if not exist "%ROOT%tools\gtk3\bin" (
    echo [WARNING] GTK3 runtime not found - PDF export may fail.
)

if not exist "%ROOT%app\app.py" (
    echo [ERROR] app\app.py not found.
    goto :fail
)

echo Checking Google Cloud authentication...
where gcloud >nul 2>&1
if errorlevel 1 (
    echo [ERROR] gcloud CLI not found on PATH.
    echo         Install: https://cloud.google.com/sdk/docs/install
    goto :fail
)

call gcloud auth application-default print-access-token >nul 2>&1
if errorlevel 1 (
    echo Credentials missing or expired - opening browser to sign in...
    call gcloud auth application-default login
    if errorlevel 1 (
        echo [ERROR] Google Cloud login failed or was cancelled.
        goto :fail
    )
) else (
    echo Google Cloud credentials are valid.
)
echo.

set "PATH=%ROOT%tools\doxygen;%ROOT%tools\node;%ROOT%tools\mmdc\node_modules\.bin;%ROOT%tools\gtk3\bin;%PATH%"
set "PYTHONNOUSERSITE=1"
set "WEASYPRINT_DLL_DIRECTORIES=%ROOT%tools\gtk3\bin"
set "PUPPETEER_CACHE_DIR=%ROOT%tools\mmdc\.cache\puppeteer"

echo All checks passed. Launching EmbeddedDocGen...
echo.

start "" http://localhost:8501
"%ROOT%python\python.exe" -m streamlit run "%ROOT%app\app.py" --server.headless true

if errorlevel 1 (
    echo [ERROR] Streamlit exited with an error. See above.
    goto :fail
)
goto :eof

:fail
echo.
echo Startup failed - see message(s) above.
pause
exit /b 1
```

The `call` before `gcloud` is required — `gcloud` is itself a batch script, and invoking one batch script from another without `call` can terminate the entire console with no error shown.

---

## Step 16 — Test locally

```powershell
cd EmbeddedDocGen
.\Launch.bat
```

Browser should open to `localhost:8501`. Console should show `[INFO] Registered GTK3 DLL directory: ...`.

Upload a test file, generate a doc. Confirm the state machine diagram renders and PDF export produces a file.

---

## Step 17 — Test on a second, clean machine

1. Copy the whole `EmbeddedDocGen` folder to a PC that's never had this installed — network share or company Drive/SharePoint. Not email (too large), not git (GitHub blocks files over 100MB).
2. Repeat Step 3 on that PC (Cloud SDK is per-machine).
3. Run `Launch.bat`, console visible.
4. Generate a full doc including a state machine diagram and PDF export.

If launch fails, the console's `[ERROR]` line identifies which check failed.

If PDF export throws an `OSError` about a `.dll`: add a Windows Defender exclusion for the folder (Windows Security → Virus & threat protection → Manage settings → Exclusions).

If diagrams fail with "Could not find Chrome": Step 12's `PUPPETEER_CACHE_DIR` setup needs to be redone, then recopy `tools\mmdc\` to the target machine.

---

Once Step 17 passes on a second machine, the build is complete. Distributing it further just requires the folder plus a Cloud SDK install on the receiving machine.
