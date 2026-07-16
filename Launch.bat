@echo off
setlocal enabledelayedexpansion
set "ROOT=%~dp0"

echo ============================================
echo   EmbeddedDocGen - Starting up
echo ============================================
echo.

REM --- Check portable Python ---
if not exist "%ROOT%python\python.exe" (
    echo [ERROR] python\python.exe not found.
    echo         The python folder is missing or incomplete.
    goto :fail
)

REM --- Check required tools ---
if not exist "%ROOT%tools\doxygen\doxygen.exe" (
    echo [WARNING] Doxygen not found in tools\doxygen\
    echo           Call graphs and function analysis will be disabled.
    echo.
)

if not exist "%ROOT%tools\node\node.exe" (
    echo [ERROR] Node.js not found in tools\node\
    echo         Mermaid diagrams cannot render without it.
    goto :fail
)

if not exist "%ROOT%tools\mmdc\node_modules\.bin\mmdc.cmd" (
    echo [ERROR] mermaid-cli not found in tools\mmdc\node_modules\.bin\
    echo         Run: tools\node\npm.cmd install @mermaid-js/mermaid-cli
    echo         from inside the tools\mmdc folder.
    goto :fail
)

if not exist "%ROOT%tools\gtk3\bin" (
    echo [WARNING] GTK3 runtime not found in tools\gtk3\bin\
    echo           PDF export via WeasyPrint will likely fail.
    echo.
)

REM --- Check app entry point ---
if not exist "%ROOT%app\app.py" (
    echo [ERROR] app\app.py not found.
    goto :fail
)

REM --- Google Cloud authentication: check, and auto-trigger login if needed ---
echo Checking Google Cloud authentication...
where gcloud >nul 2>&1
if errorlevel 1 (
    echo [ERROR] gcloud CLI not found on PATH.
    echo         Install the Google Cloud SDK first: https://cloud.google.com/sdk/docs/install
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

REM --- Build PATH with all portable tools ---
set "PATH=%ROOT%tools\doxygen;%ROOT%tools\node;%ROOT%tools\mmdc\node_modules\.bin;%ROOT%tools\gtk3\bin;%PATH%"
set "PYTHONNOUSERSITE=1"

REM --- Explicitly point WeasyPrint's DLL loader at the GTK3 folder.
REM     PATH alone isn't always enough for cffi/ffi.dlopen to resolve
REM     GTK3's internal dependency chain on Windows - this env var makes
REM     WeasyPrint call os.add_dll_directory() on this folder directly.
REM     See: https://github.com/Kozea/WeasyPrint issues #589, #721, #1240 ---
set "WEASYPRINT_DLL_DIRECTORIES=%ROOT%tools\gtk3\bin"

REM --- Point Puppeteer (used internally by mmdc) at the portable Chromium
REM     copy bundled inside tools\mmdc\.cache\puppeteer, instead of the
REM     per-user %USERPROFILE%\.cache\puppeteer default - which wouldn't
REM     exist on any machine other than the one mmdc was originally
REM     installed on. ---
set "PUPPETEER_CACHE_DIR=%ROOT%tools\mmdc\.cache\puppeteer"

echo All checks passed. Launching EmbeddedDocGen...
echo.

start "" http://localhost:8501

"%ROOT%python\python.exe" -m streamlit run "%ROOT%app\app.py" --server.headless true

if errorlevel 1 (
    echo.
    echo [ERROR] Streamlit exited with an error. See above.
    goto :fail
)

goto :eof

:fail
echo.
echo ============================================
echo   Startup failed - see message(s) above.
echo ============================================
pause
exit /b 1