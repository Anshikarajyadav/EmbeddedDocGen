import io
import logging
import re
import zipfile
from collections import defaultdict
from pathlib import Path, PureWindowsPath

logger = logging.getLogger(__name__)

SOURCE_EXTENSIONS = {".c", ".cpp", ".h", ".hpp", ".cc", ".cxx", ".hxx"}

IMPL_EXTENSIONS = {".c", ".cpp", ".cc", ".cxx"}
HDR_EXTENSIONS  = {".h", ".hpp", ".hxx"}

MAX_FILE_CHARS = 40_000

FILES_PER_BATCH = 10

MAX_BUNDLE_CHARS = 400_000

def _is_source(name: str) -> bool:
    return Path(name).suffix.lower() in SOURCE_EXTENSIONS

def _truncate(text: str, limit: int, label: str) -> str:
    if len(text) <= limit:
        return text
    cut = text[:limit]
    return cut + f"\n\n/* ... [{label}: truncated at {limit} chars] ... */\n"

def _decode(data: bytes, name: str) -> str:
    for enc in ("utf-8", "latin-1", "cp1252"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    logger.warning("Could not decode %s — using latin-1 with replace", name)
    return data.decode("latin-1", errors="replace")

def _file_header(fname: str) -> str:
    return f"\n\n{'='*60}\n// FILE: {fname}\n{'='*60}\n"

def _safe_member_path(inner_name: str) -> str | None:
    if not inner_name:
        return None
    norm = inner_name.replace("\\", "/")
    if norm.startswith("/") or PureWindowsPath(inner_name).is_absolute():
        return None
    parts = [p for p in norm.split("/") if p not in ("", ".")]
    if any(p == ".." for p in parts):
        return None
    if not parts:
        return None
    return "/".join(parts)

_SECRET_KEYWORDS = r'(?:api[_-]?key|secret|passwd|password|access[_-]?key|auth[_-]?token|token|psk)'

_SECRET_PATTERNS = [
    ("PEM private key block",
     re.compile(
         r'-----BEGIN (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----'
         r'.*?'
         r'-----END (?:RSA |EC |DSA |OPENSSH |ENCRYPTED )?PRIVATE KEY-----',
         re.DOTALL,
     )),
    ("AWS access key ID",
     re.compile(r'\bAKIA[0-9A-Z]{16}\b')),
    ("C #define secret-like macro",
     re.compile(
         rf'(?im)^\s*#\s*define\s+\w*{_SECRET_KEYWORDS}\w*\s+["\']?[A-Za-z0-9_\-./+]{{6,}}["\']?'
     )),
    ("generic secret-like assignment",
     re.compile(
         rf'(?i)\b\w*{_SECRET_KEYWORDS}\w*\b'
         r'\s*(?:\[[^\]\n]{0,20}\])?'
         r'\s*[:=]\s*["\']?[A-Za-z0-9_\-./+]{6,}["\']?'
     )),
    ("bearer token",
     re.compile(r'(?i)\bbearer\s+[A-Za-z0-9\-_.]{20,}')),
]

def _scrub_secrets(text: str, fname: str) -> str:
    for label, pattern in _SECRET_PATTERNS:
        text, n = pattern.subn("[REDACTED_SECRET]", text)
        if n:
            logger.warning(
                "Redacted %d possible %s match(es) in %s before use — "
                "review this file manually if that's unexpected.",
                n, label, fname,
            )
    return text

def is_zip_upload(uploaded_files: list) -> bool:
    return (
        len(uploaded_files) == 1
        and uploaded_files[0].name.lower().endswith(".zip")
    )

def extract_uploaded_files(uploaded_files: list) -> dict[str, str]:
    sources: dict[str, str] = {}
    for uf in uploaded_files:
        name = uf.name
        data = uf.read()
        if name.lower().endswith(".zip"):
            sources.update(_unpack_zip(data, name))
        elif _is_source(name):
            text = _decode(data, name)
            text = _scrub_secrets(text, name)
            sources[name] = _truncate(text, MAX_FILE_CHARS, name)
            logger.debug("Loaded source file: %s (%d chars)", name, len(sources[name]))
        else:
            logger.warning("Skipping unsupported file: %s", name)
    logger.info("Ingested %d source file(s).", len(sources))
    return sources

def _unpack_zip(data: bytes, zip_name: str) -> dict[str, str]:
    result: dict[str, str] = {}
    skipped_unsafe = 0
    try:
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            for entry in zf.infolist():
                if entry.is_dir():
                    continue
                safe_inner = _safe_member_path(entry.filename)
                if safe_inner is None:
                    skipped_unsafe += 1
                    logger.warning(
                        "Skipping unsafe zip entry (possible path traversal): %s",
                        entry.filename,
                    )
                    continue
                if not _is_source(safe_inner):
                    continue
                try:
                    raw = zf.read(entry.filename)
                    text = _decode(raw, safe_inner)
                    text = _scrub_secrets(text, safe_inner)
                    display_name = f"{zip_name}/{safe_inner}"
                    result[display_name] = _truncate(text, MAX_FILE_CHARS, display_name)
                    logger.debug("Extracted %s from zip", safe_inner)
                except Exception as exc:
                    logger.warning("Could not read %s from zip: %s", safe_inner, exc)
    except zipfile.BadZipFile as exc:
        logger.error("Bad zip file %s: %s", zip_name, exc)
    if skipped_unsafe:
        logger.warning(
            "Skipped %d unsafe entry/entries in %s (path traversal attempt).",
            skipped_unsafe, zip_name,
        )
    return result

def extract_zip_bytes(data: bytes, zip_name: str) -> dict[str, str]:
    return _unpack_zip(data, zip_name)

def group_sources_by_stem(sources: dict[str, str]) -> dict[str, dict[str, str]]:
    bucket: dict[tuple, list] = defaultdict(list)
    for display_name, text in sources.items():
        p    = Path(display_name)
        parts = p.parts
        if len(parts) >= 2 and parts[0].endswith(".zip"):
            inner = Path(*parts[1:])
        else:
            inner = p
        stem = inner.stem.lower()
        dir_ = str(inner.parent)
        key  = (dir_, stem)
        bucket[key].append((display_name, text))

    groups: dict[str, dict[str, str]] = {}
    for (dir_, stem), members in bucket.items():
        if dir_ and dir_ != ".":
            label = f"{dir_}/{stem}".replace("\\", "/")
        else:
            label = stem

        def _sort_key(pair):
            ext = Path(pair[0]).suffix.lower()
            return (0 if ext in IMPL_EXTENSIONS else 1, pair[0])

        members.sort(key=_sort_key)
        groups[label] = {name: text for name, text in members}

    logger.info(
        "Stem-grouped %d file(s) into %d module group(s).",
        len(sources), len(groups),
    )
    return groups

def get_grouped_sources(sources: dict[str, str]) -> list:
    groups = group_sources_by_stem(sources)
    result = []
    for label, members in groups.items():
        file_names = list(members.keys())
        parts = [_file_header(fname) + text for fname, text in members.items()]
        bundle_text = "".join(parts)
        result.append((label, file_names, bundle_text))
    logger.info("Prepared %d grouped bundle(s).", len(result))
    return result

def get_individual_sources(sources: dict[str, str]) -> list:
    result = []
    for fname, text in sources.items():
        bundle_text = _file_header(fname) + text
        result.append((fname, bundle_text))
    logger.info("Prepared %d individual file bundle(s).", len(result))
    return result

def bundle_sources(sources: dict[str, str]) -> str:
    parts: list[str] = []
    total = 0
    for fname, text in sources.items():
        chunk = _file_header(fname) + text
        if total + len(chunk) > MAX_BUNDLE_CHARS:
            remaining = MAX_BUNDLE_CHARS - total
            if remaining < 200:
                parts.append(f"\n\n/* ... bundle truncated at {MAX_BUNDLE_CHARS} chars ... */")
                break
            parts.append(chunk[:remaining])
            parts.append(
                f"\n\n/* ... rest of {fname} omitted — bundle limit reached ... */"
            )
            break
        parts.append(chunk)
        total += len(chunk)
    return "".join(parts)

def bundle_sources_batched(sources: dict[str, str]) -> list:
    items = list(sources.items())
    batches: list = []

    for i in range(0, len(items), FILES_PER_BATCH):
        batch_items = items[i : i + FILES_PER_BATCH]
        file_names = [fname for fname, _ in batch_items]
        parts: list[str] = []
        total = 0

        for fname, text in batch_items:
            chunk = _file_header(fname) + text
            if total + len(chunk) > MAX_BUNDLE_CHARS:
                remaining = MAX_BUNDLE_CHARS - total
                if remaining > 200:
                    parts.append(chunk[:remaining])
                    parts.append(
                        f"\n\n/* ... rest of {fname} omitted — batch limit reached ... */"
                    )
                break
            parts.append(chunk)
            total += len(chunk)

        bundle_text = "".join(parts)
        batches.append((file_names, bundle_text))
        logger.debug(
            "Batch %d: %d file(s), %d chars",
            len(batches), len(file_names), len(bundle_text),
        )

    logger.info(
        "Created %d batch(es) from %d source file(s).", len(batches), len(items)
    )
    return batches