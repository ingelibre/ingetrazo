# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Catalog-backed install and update operations for third-party extensions."""
from __future__ import annotations

import hashlib
import io
import json
import logging
import os
import re
import shutil
import stat
import urllib.error
import urllib.parse
import urllib.request
import uuid
import zipfile
from collections.abc import Iterable
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path, PurePosixPath

from core.extensions import is_newer_version, user_plugins_dir
from core.version import USER_AGENT, __version__

CATALOG_URL = (
    "https://raw.githubusercontent.com/ingelibre/"
    "ingetrazo-extensions/main/catalog.json")
REVIEWED_URL = (
    "https://raw.githubusercontent.com/ingelibre/"
    "ingetrazo-extensions/main/reviewed.toml")
TIMEOUT = 20
MAX_CATALOG_BYTES = 2 * 1024 * 1024
MAX_DOWNLOAD_BYTES = 64 * 1024 * 1024
MAX_ARCHIVE_FILES = 2000
MAX_EXTRACTED_BYTES = 128 * 1024 * 1024
_EXTENSION_SOURCES_KEY = "extensions/custom_sources"
_ID_RE = re.compile(r"^[a-zA-Z0-9_-]+$")
_SHA_RE = re.compile(r"^[0-9a-fA-F]{64}$")
#: The catalog's short print of a screenshot: 16 hex of its SHA-256.
_SHOT_SHA_RE = re.compile(r"^[0-9a-f]{16}$")
_IMAGE_SUFFIXES = (".png", ".jpg", ".jpeg", ".webp")


class ExtensionManagerError(Exception):
    """A catalog or installation operation could not be completed safely."""


@dataclass(frozen=True)
class Extension:
    id: str
    version: str
    author: str
    license: str
    repository: str
    download: str
    sha256: str
    minimum_version: str
    name: dict[str, str]
    summary: dict[str, str]
    tags: tuple[str, ...]
    screenshot: str | None = None
    updated_at: str | None = None
    #: The catalog's small copy of the screenshot (``thumbs/<thumb>``),
    #: what a card shows; None when the catalog has none.
    thumb: str | None = None
    #: 16 hex of the screenshot's SHA-256: a new one means a new picture
    #: under the same name, so the cached copy is fetched again.
    screenshot_sha: str | None = None
    #: An extension that ships inside IngeTrazo (``examples/extensions``):
    #: the local file or folder it installs from — nothing is downloaded.
    bundled: str | None = None
    #: Local package selected from a user-added source.
    local_path: str | None = None
    #: Name of a user-added catalog or folder source, when applicable.
    source_name: str | None = None
    #: Address or folder of that source, which tells apart two sources of
    #: the same name; None for the IngeTrazo catalog.
    source: str | None = None


@dataclass(frozen=True)
class CatalogSnapshot:
    extensions: list[Extension]
    reviewed: dict[str, dict]
    fetched_at: str
    from_cache: bool
    source_errors: tuple[str, ...] = ()
    #: Entries of user-added sources whose id an earlier source already
    #: lists. They never replace that entry on their own: the user picks one
    #: on its card (:func:`choose_entries`).
    alternatives: tuple[Extension, ...] = ()


def _get(url: str, limit: int) -> bytes:
    from core.tls import https_context
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        with urllib.request.urlopen(request, timeout=TIMEOUT,
                                    context=https_context()) as response:
            if not response.geturl().startswith("https://"):
                raise ExtensionManagerError(
                    "The download redirected to a non-HTTPS address.")
            data = response.read(limit + 1)
    except (urllib.error.URLError, OSError, ValueError) as exc:
        raise ExtensionManagerError(f"Could not download {url}: {exc}") from exc
    if len(data) > limit:
        raise ExtensionManagerError("The downloaded file is too large.")
    return data


def _text_map(value, field: str) -> dict[str, str]:
    if not isinstance(value, dict) or not all(
            isinstance(k, str) and isinstance(v, str)
            for k, v in value.items()):
        raise ExtensionManagerError(f"Invalid {field} in extension catalog.")
    return value


def _safe_image_name(name: object) -> bool:
    return (isinstance(name, str) and bool(name)
            and "/" not in name and "\\" not in name
            and PurePosixPath(name).suffix.lower() in _IMAGE_SUFFIXES)


def _parse_extension(raw: object, *, local_root: Path | None = None,
                     source_name: str | None = None) -> Extension:
    if not isinstance(raw, dict):
        raise ExtensionManagerError("Invalid extension entry in catalog.")
    ident = raw.get("id")
    if not isinstance(ident, str) or not _ID_RE.fullmatch(ident):
        raise ExtensionManagerError("Invalid extension ID in catalog.")
    strings = ("version", "author", "license", "repository", "download",
               "sha256", "ingetrazo")
    if any(not isinstance(raw.get(key), str) or not raw[key]
           for key in strings):
        raise ExtensionManagerError(
            f"Extension {ident!r} has incomplete catalog metadata.")
    if not _SHA_RE.fullmatch(raw["sha256"]):
        raise ExtensionManagerError(
            f"Extension {ident!r} has an invalid SHA-256 digest.")
    local_path = None
    if local_root is None:
        if not raw["download"].startswith("https://"):
            raise ExtensionManagerError(
                f"Extension {ident!r} does not use an HTTPS download URL.")
    else:
        local_path = _resolve_source_path(local_root, raw["download"])
    tags = raw.get("tags", [])
    if not isinstance(tags, list) or not all(isinstance(t, str) for t in tags):
        raise ExtensionManagerError(f"Extension {ident!r} has invalid tags.")
    screenshot = raw.get("screenshot")
    if screenshot is not None and not (
            isinstance(screenshot, str)
            and "/" not in screenshot and "\\" not in screenshot
            and PurePosixPath(screenshot).suffix.lower() in _IMAGE_SUFFIXES):
        raise ExtensionManagerError(
            f"Extension {ident!r} has an invalid screenshot filename.")
    # Both only speed up the cards: a bad one is dropped, never the
    # extension.
    thumb = raw.get("thumb")
    if thumb is not None and not _safe_image_name(thumb):
        thumb = None
    screenshot_sha = raw.get("screenshot_sha")
    if not (isinstance(screenshot_sha, str)
            and _SHOT_SHA_RE.fullmatch(screenshot_sha)):
        screenshot_sha = None
    updated_at = raw.get("updated_at")
    if updated_at is not None and not isinstance(updated_at, str):
        raise ExtensionManagerError(
            f"Extension {ident!r} has an invalid update date.")
    return Extension(
        id=ident,
        version=raw["version"],
        author=raw["author"],
        license=raw["license"],
        repository=raw["repository"],
        download=raw["download"],
        sha256=raw["sha256"].lower(),
        minimum_version=raw["ingetrazo"],
        name=_text_map(raw.get("name"), "name"),
        summary=_text_map(raw.get("summary"), "summary"),
        tags=tuple(tags),
        screenshot=None if source_name is not None else screenshot,
        updated_at=updated_at,
        thumb=thumb,
        screenshot_sha=screenshot_sha,
        local_path=local_path,
        source_name=source_name,
    )


def _parse_catalog(catalog_data: bytes, reviewed_data: bytes,
                   fetched_at: str, from_cache: bool, *,
                   local_root: Path | None = None,
                   source_name: str | None = None) -> CatalogSnapshot:
    try:
        catalog = json.loads(catalog_data)
        import tomllib
        reviewed = tomllib.loads(reviewed_data.decode("utf-8"))
    except (UnicodeError, json.JSONDecodeError, ValueError) as exc:
        raise ExtensionManagerError(
            f"The extension catalog is invalid: {exc}") from exc
    if not isinstance(catalog, dict) or catalog.get("format") != 1:
        raise ExtensionManagerError("Unsupported extension catalog format.")
    raw_extensions = catalog.get("extensions")
    if not isinstance(raw_extensions, list):
        raise ExtensionManagerError("The extension catalog has no entries.")
    extensions = [
        _parse_extension(raw, local_root=local_root,
                         source_name=source_name)
        for raw in raw_extensions]
    ids = [extension.id for extension in extensions]
    if len(ids) != len(set(ids)):
        raise ExtensionManagerError("The catalog contains duplicate IDs.")
    if not isinstance(reviewed, dict):
        raise ExtensionManagerError("The reviewed-extension list is invalid.")
    return CatalogSnapshot(extensions, reviewed, fetched_at, from_cache)


def _resolve_source_path(root: Path, relative: str) -> str:
    base = root.resolve()
    path = Path(relative)
    if path.is_absolute():
        raise ExtensionManagerError(
            "Local catalog downloads must use relative paths.")
    try:
        resolved = (base / path).resolve()
        resolved.relative_to(base)
    except (OSError, ValueError) as exc:
        raise ExtensionManagerError(
            "A local catalog download points outside its source folder.") from exc
    if not resolved.is_file() and not resolved.is_dir():
        raise ExtensionManagerError(
            f"Local extension package does not exist: {relative}")
    if resolved.is_dir() and not (resolved / "__init__.py").is_file():
        raise ExtensionManagerError(
            f"Local extension package folder has no __init__.py: {relative}")
    return str(resolved)


def normalize_extension_source(kind: str, location: str,
                               *, require_exists: bool = True) -> dict[str, str]:
    """Validate and normalize one user-added catalog URL or local folder."""
    value = location.strip()
    if kind == "catalog":
        try:
            parsed = urllib.parse.urlsplit(value)
        except ValueError as exc:
            raise ExtensionManagerError(
                "Enter a valid HTTPS catalog URL.") from exc
        if (parsed.scheme.lower() != "https" or not parsed.netloc
                or not parsed.hostname or parsed.username or parsed.password):
            raise ExtensionManagerError(
                "Catalog sources must be HTTPS URLs without credentials.")
        return {"kind": kind, "location": value, "name": parsed.netloc}
    if kind == "folder":
        try:
            path = Path(value).expanduser().resolve()
        except OSError as exc:
            raise ExtensionManagerError(
                f"Could not access local source folder: {exc}") from exc
        if require_exists and not path.is_dir():
            raise ExtensionManagerError(
                "Choose an existing local source folder.")
        return {"kind": kind, "location": str(path),
                "name": path.name or str(path)}
    raise ExtensionManagerError("Unknown extension source type.")


def load_extension_sources() -> list[dict[str, str]]:
    """Read custom sources from the user's application settings."""
    from PySide6.QtCore import QSettings

    raw = QSettings().value(_EXTENSION_SOURCES_KEY, "[]", type=str)
    try:
        entries = json.loads(raw)
    except (TypeError, ValueError):
        logging.getLogger("ingetrazo.extensions").warning(
            "invalid saved extension sources")
        return []
    if not isinstance(entries, list):
        return []
    sources = []
    for entry in entries:
        if not isinstance(entry, dict):
            continue
        try:
            source = normalize_extension_source(
                entry.get("kind", ""), entry.get("location", ""),
                require_exists=False)
        except (AttributeError, ExtensionManagerError):
            continue
        if source not in sources:
            sources.append(source)
    return sources


def save_extension_sources(sources: Iterable[dict[str, str]]) -> None:
    """Persist user-added sources without accepting arbitrary settings data."""
    from PySide6.QtCore import QSettings

    normalized = []
    for entry in sources:
        try:
            source = normalize_extension_source(
                entry.get("kind", ""), entry.get("location", ""),
                require_exists=False)
        except (AttributeError, ExtensionManagerError):
            continue
        if source not in normalized:
            normalized.append(source)
    QSettings().setValue(_EXTENSION_SOURCES_KEY,
                         json.dumps(normalized, ensure_ascii=False))


def _local_extension(path: Path, source_name: str) -> Extension:
    digest = _local_bundle_digest(path)
    metadata_path = (path / "extension.json"
                     if path.is_dir() else path.with_suffix(".json"))
    if metadata_path.is_symlink():
        raise ExtensionManagerError(
            f"Local extension metadata for {path.name!r} cannot be a "
            "symbolic link.")
    try:
        if metadata_path.stat().st_size > MAX_CATALOG_BYTES:
            raise ExtensionManagerError(
                f"Local extension metadata for {path.name!r} is too large.")
        metadata = json.loads(metadata_path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        metadata = {}
    except (OSError, UnicodeError, ValueError):
        metadata = {}
    if not isinstance(metadata, dict):
        metadata = {}
    ident = metadata.get("id")
    if not isinstance(ident, str) or not _ID_RE.fullmatch(ident):
        ident = path.stem if path.is_file() else path.name
    if not _ID_RE.fullmatch(ident):
        raise ExtensionManagerError(
            f"Local extension {path.name!r} has an invalid ID.")
    version = metadata.get("version")
    version = version if isinstance(version, str) and version else "Local"
    author = metadata.get("author")
    author = author if isinstance(author, str) and author else source_name
    license_name = metadata.get("license")
    license_name = (license_name if isinstance(license_name, str)
                    else "Unknown")
    repository = metadata.get("repository")
    repository = (repository if isinstance(repository, str)
                  and repository.startswith("https://") else "")
    minimum_version = metadata.get("ingetrazo", __version__)
    if not isinstance(minimum_version, str):
        minimum_version = __version__
    name = metadata.get("name")
    if isinstance(name, str):
        name = {"en": name}
    if not isinstance(name, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in name.items()):
        name = {"en": ident.replace("_", " ").replace("-", " ").title()}
    summary = metadata.get("summary")
    if isinstance(summary, str):
        summary = {"en": summary}
    if not isinstance(summary, dict) or not all(
            isinstance(key, str) and isinstance(value, str)
            for key, value in summary.items()):
        summary = {"en": f"Installed from local source: {source_name}"}
    tags = metadata.get("tags", ["local"])
    if not isinstance(tags, list) or not all(
            isinstance(tag, str) for tag in tags):
        tags = ["local"]
    return Extension(
        id=ident, version=version, author=author, license=license_name,
        repository=repository, download=path.name,
        sha256=digest, minimum_version=minimum_version,
        name=name, summary=summary, tags=tuple(tags),
        local_path=str(path), source_name=source_name)


def _local_bundle_digest(path: Path) -> str:
    """Hash a bounded local package while rejecting links outside its tree."""
    if path.is_symlink():
        raise ExtensionManagerError(
            f"Local extension package {path.name!r} cannot be a symlink.")
    if path.is_file():
        try:
            if path.stat().st_size > MAX_DOWNLOAD_BYTES:
                raise ExtensionManagerError(
                    f"Local extension package {path.name!r} is too large.")
        except OSError as exc:
            raise ExtensionManagerError(
                f"Could not inspect local extension package {path}: {exc}"
            ) from exc
        return _bundle_digest(path)

    files = []
    total_size = 0
    try:
        for candidate in path.rglob("*"):
            if candidate.is_symlink():
                raise ExtensionManagerError(
                    f"Local extension package {path.name!r} contains a "
                    "symbolic link.")
            if not candidate.is_file():
                continue
            if "__pycache__" in candidate.parts or candidate.suffix == ".pyc":
                continue
            files.append(candidate)
            total_size += candidate.stat().st_size
            if len(files) > MAX_ARCHIVE_FILES:
                raise ExtensionManagerError(
                    f"Local extension package {path.name!r} has too many "
                    "files.")
            if total_size > MAX_EXTRACTED_BYTES:
                raise ExtensionManagerError(
                    f"Local extension package {path.name!r} is too large.")
    except OSError as exc:
        raise ExtensionManagerError(
            f"Could not inspect local extension package {path}: {exc}") from exc

    digest = hashlib.sha256()
    for file in sorted(files):
        digest.update(file.relative_to(path).as_posix().encode())
        digest.update(b"\0")
        digest.update(file.read_bytes())
    return digest.hexdigest()


def _load_custom_source(source: dict[str, str]) -> list[Extension]:
    kind = source["kind"]
    location = source["location"]
    name = source["name"]
    fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if kind == "catalog":
        data = _get(location, MAX_CATALOG_BYTES)
        return _parse_catalog(
            data, b"", fetched_at, False, source_name=name).extensions

    root = Path(location).expanduser().resolve()
    if not root.is_dir():
        raise ExtensionManagerError(
            f"Local source folder is unavailable: {root}")
    catalog_path = root / "catalog.json"
    if catalog_path.exists() or catalog_path.is_symlink():
        catalog_path = Path(_resolve_source_path(root, "catalog.json"))
    if catalog_path.is_file():
        try:
            catalog_data = catalog_path.read_bytes()
        except OSError as exc:
            raise ExtensionManagerError(
                f"Could not read {catalog_path}: {exc}") from exc
        if len(catalog_data) > MAX_CATALOG_BYTES:
            raise ExtensionManagerError("The local catalog is too large.")
        return _parse_catalog(
            catalog_data, b"", fetched_at, False,
            local_root=root, source_name=name).extensions

    if (root / "__init__.py").is_file():
        candidates = [root]
    else:
        candidates = []
        pending = [root]
        while pending:
            folder = pending.pop()
            try:
                children = sorted(
                    folder.iterdir(),
                    key=lambda path: path.name.casefold(),
                    reverse=True)
            except OSError as exc:
                logging.getLogger("ingetrazo.extensions").warning(
                    "could not scan local extension folder %s: %s",
                    folder, exc)
                continue
            for path in children:
                if path.name.startswith((".", "_")) or path.is_symlink():
                    continue
                if path.is_file() and path.suffix.lower() in (".py", ".zip"):
                    candidates.append(path)
                elif path.is_dir():
                    if (path / "__init__.py").is_file():
                        candidates.append(path)
                    else:
                        pending.append(path)
        candidates.sort(
            key=lambda path: path.relative_to(root).as_posix().casefold())

    extensions = []
    for path in candidates:
        try:
            extensions.append(_local_extension(path, name))
        except (ExtensionManagerError, OSError, ValueError) as exc:
            logging.getLogger("ingetrazo.extensions").warning(
                "skipping local extension %s: %s", path, exc)
    if not extensions:
        raise ExtensionManagerError(
            f"No .py, .zip, or extension package folders found in {root}.")
    return extensions


def catalog_cache_path() -> Path:
    """Per-user cache for the catalog and its matching review hashes."""
    return user_plugins_dir().parent / "catalog-cache.json"


def load_cached_catalog() -> CatalogSnapshot | None:
    path = catalog_cache_path()
    try:
        data = json.loads(path.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return None
    except (OSError, UnicodeError, ValueError) as exc:
        logging.getLogger("ingetrazo.extensions").warning(
            "could not read extension catalog cache %s: %s", path, exc)
        return None
    if not isinstance(data, dict):
        logging.getLogger("ingetrazo.extensions").warning(
            "invalid extension catalog cache at %s", path)
        return None
    catalog_data = data.get("catalog")
    reviewed_data = data.get("reviewed")
    fetched_at = data.get("fetched_at")
    if (not isinstance(catalog_data, dict)
            or not isinstance(reviewed_data, str)
            or not isinstance(fetched_at, str)):
        logging.getLogger("ingetrazo.extensions").warning(
            "incomplete extension catalog cache at %s", path)
        return None
    try:
        return _parse_catalog(
            json.dumps(catalog_data).encode("utf-8"),
            reviewed_data.encode("utf-8"), fetched_at, True)
    except ExtensionManagerError as exc:
        logging.getLogger("ingetrazo.extensions").warning(
            "invalid extension catalog cache %s: %s", path, exc)
        return None


def refresh_catalog(
        sources: Iterable[dict[str, str]] = ()) -> CatalogSnapshot:
    """Fetch and validate online catalog data, caching a complete snapshot.

    If the network is unavailable, a previously validated cache is returned
    instead. User-added sources are loaded independently, so one bad source
    never hides entries from another source.
    """
    sources = list(sources)
    official_error = None
    try:
        with ThreadPoolExecutor(max_workers=2) as executor:
            catalog_future = executor.submit(
                _get, CATALOG_URL, MAX_CATALOG_BYTES)
            reviewed_future = executor.submit(
                _get, REVIEWED_URL, MAX_CATALOG_BYTES)
            catalog_data = catalog_future.result()
            reviewed_data = reviewed_future.result()
        fetched_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        snapshot = _parse_catalog(
            catalog_data, reviewed_data, fetched_at, False)
    except (ExtensionManagerError, OSError) as exc:
        cached = load_cached_catalog()
        if cached is None:
            if not sources:
                raise
            snapshot = CatalogSnapshot(
                [], {}, datetime.now(timezone.utc).isoformat(
                    timespec="seconds"), True)
            official_error = str(exc)
        else:
            logging.getLogger("ingetrazo.extensions").info(
                "using cached extension catalog after refresh failed: %s",
                exc)
            snapshot = cached
    else:
        path = catalog_cache_path()
        try:
            path.parent.mkdir(parents=True, exist_ok=True)
            temporary = path.with_suffix(path.suffix + ".part")
            temporary.write_text(json.dumps({
                "catalog": json.loads(catalog_data),
                "reviewed": reviewed_data.decode("utf-8"),
                "fetched_at": fetched_at,
            }, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
            temporary.replace(path)
        except OSError:
            logging.getLogger("ingetrazo.extensions").warning(
                "could not cache extension catalog at %s", path,
                exc_info=True)

    extensions = list(snapshot.extensions)
    known = {extension.id for extension in extensions}
    packages = {(extension.id, extension.sha256) for extension in extensions}
    alternatives = []
    errors = ([f"IngeTrazo catalog: {official_error}"]
              if official_error else [])
    if sources:
        with ThreadPoolExecutor(max_workers=min(4, len(sources))) as executor:
            futures = [executor.submit(_load_custom_source, source)
                       for source in sources]
            results = []
            for source, future in zip(sources, futures):
                try:
                    results.append((source, future.result(), None))
                except (ExtensionManagerError, OSError, ValueError) as exc:
                    results.append((source, None, exc))
    else:
        results = []
    for source, source_extensions, error in results:
        if error is not None:
            errors.append(f"{source['name']}: {error}")
            logging.getLogger("ingetrazo.extensions").warning(
                "could not load extension source %s: %s",
                source["name"], error)
            continue
        for extension in source_extensions:
            # The very same package adds nothing to choose from.
            if (extension.id, extension.sha256) in packages:
                continue
            packages.add((extension.id, extension.sha256))
            extension = replace(extension, source=source["location"])
            if extension.id in known:
                alternatives.append(extension)
                continue
            known.add(extension.id)
            extensions.append(extension)
    return CatalogSnapshot(extensions, snapshot.reviewed,
                           snapshot.fetched_at,
                           snapshot.from_cache and official_error is None,
                           tuple(errors), tuple(alternatives))


def choose_entries(snapshot: CatalogSnapshot,
                   chosen: dict[str, str | None] | None = None,
                   ) -> list[Extension]:
    """The entry each extension's card shows, one per id: the source picked
    in ``chosen`` (id -> source), else the one the installed copy came from,
    else the first that lists it — the IngeTrazo catalog before any other.
    A newer version elsewhere never wins by itself: anyone can publish a
    high version number under the id of a reviewed extension."""
    chosen = chosen or {}
    others: dict[str, list[Extension]] = {}
    for extension in snapshot.alternatives:
        others.setdefault(extension.id, []).append(extension)
    entries = []
    for first in snapshot.extensions:
        candidates = [first, *others.get(first.id, ())]
        if len(candidates) > 1:
            if first.id in chosen:
                wanted = chosen[first.id]
            else:
                info = installed_info(first.id) or {}
                # A copy installed before sources were written down is told
                # by its hash.
                wanted = info.get("source") or next(
                    (c.source for c in candidates
                     if c.sha256 == info.get("sha256")), first.source)
            first = next((c for c in candidates if c.source == wanted), first)
        entries.append(first)
    return entries


def load_catalog() -> tuple[list[Extension], dict[str, dict]]:
    """Compatibility wrapper returning catalog entries and review hashes."""
    snapshot = refresh_catalog()
    return snapshot.extensions, snapshot.reviewed


def display_name(extension: Extension, language: str) -> str:
    lang = language.lower().replace("_", "-").split("-", 1)[0]
    return (extension.name.get(lang) or extension.name.get("en")
            or next(iter(extension.name.values()), extension.id))


def display_summary(extension: Extension, language: str) -> str:
    lang = language.lower().replace("_", "-").split("-", 1)[0]
    return (extension.summary.get(lang) or extension.summary.get("en")
            or next(iter(extension.summary.values()), ""))


def is_reviewed(extension: Extension, reviewed: dict[str, dict]) -> bool:
    entry = reviewed.get(extension.id)
    return (isinstance(entry, dict)
            and str(entry.get("sha256", "")).lower() == extension.sha256)


# ``os.path`` below, not ``Path.exists``/``is_file``: up to Python 3.13 those
# RAISE on what cannot be read, and one unreadable extension folder kept the
# whole manager from opening (#1152).

def _managed_target(ident: str) -> tuple[Path, bool]:
    root = user_plugins_dir()
    folder = root / ident
    flat = root / f"{ident}.py"
    if os.path.lexists(folder):
        if folder.is_symlink():
            return folder, False
        metadata = folder / "extension.json"
        if not os.path.isdir(folder) or not os.path.isfile(metadata):
            return folder, False
        try:
            data = json.loads(metadata.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return folder, False
        return folder, isinstance(data, dict) and data.get("id") == ident
    if os.path.lexists(flat):
        return flat, False
    return folder, True


def installed_info(ident: str) -> dict | None:
    target, managed = _managed_target(ident)
    if not managed or not os.path.isdir(target):
        return None
    try:
        data = json.loads((target / "extension.json").read_text(
            encoding="utf-8"))
    except (OSError, ValueError):
        return None
    return data if isinstance(data, dict) else None


def is_current(extension: Extension, info: dict | None = None) -> bool:
    """Whether the installed copy of ``extension`` is this very entry: the
    same hash, or the copy shipped inside IngeTrazo at the same version.
    A shipped package folder (En vivo) and the catalog's zip of it hash
    differently, and an update offered right after the first start would
    only reinstall the same files (18-12)."""
    if info is None:
        info = installed_info(extension.id)
    if info is None:
        return False
    sha = info.get("sha256")
    if sha == extension.sha256:
        return True
    if info.get("download") or info.get("version") != extension.version:
        return False
    shipped = {e.id: e.sha256 for e in bundled_extensions()}
    return shipped.get(extension.id) == sha


def is_downgrade(extension: Extension, info: dict | None) -> bool:
    """Whether the installed copy is newer than ``extension``, so that
    installing the entry goes back a version instead of updating."""
    return info is not None and is_newer_version(
        info.get("version"), extension.version)


def extension_startup_state() -> dict[str, dict]:
    """Snapshot managed extension files and enabled state for this app run."""
    root = user_plugins_dir()
    try:
        entries = list(root.iterdir())
    except FileNotFoundError:
        return {}
    except OSError:
        logging.getLogger("ingetrazo.extensions").warning(
            "could not read installed extensions at startup: %s",
            root, exc_info=True)
        return {}

    state = {}
    for folder in entries:
        if (folder.name.startswith(".") or folder.is_symlink()
                or not folder.is_dir()):
            continue
        try:
            metadata = json.loads((folder / "extension.json").read_text(
                encoding="utf-8"))
        except (OSError, ValueError):
            continue
        if not isinstance(metadata, dict):
            continue
        ident = metadata.get("id")
        if not isinstance(ident, str) or not _ID_RE.fullmatch(ident):
            continue
        state[ident] = {
            "sha256": metadata.get("sha256"),
            "enabled": not (folder / ".disabled").is_file(),
        }
    return state


def restart_required(ident: str, startup_state: dict[str, dict]) -> bool:
    """Whether the current installation differs from what this run started."""
    current = installed_info(ident)
    startup = startup_state.get(ident)
    if current is None:
        return startup is not None
    was_enabled = bool(startup and startup.get("enabled"))
    enabled = is_extension_enabled(ident)
    if enabled != was_enabled:
        return True
    return enabled and (
        startup is None or current.get("sha256") != startup.get("sha256"))


def installation_conflict(ident: str) -> bool:
    target, managed = _managed_target(ident)
    return os.path.lexists(target) and not managed


def uninstall_extension(ident: str) -> None:
    """Remove an extension only when its directory is manager-owned."""
    target, managed = _managed_target(ident)
    if not target.exists() or not managed or not target.is_dir():
        raise ExtensionManagerError(
            f"{ident!r} is not an installed extension managed by IngeTrazo.")
    shutil.rmtree(target)


def _python_fingerprint(path: Path) -> tuple[str | None, frozenset[str]]:
    """``(sha256 of the entry module, the package's module paths)`` of an
    installed plugin — a loose ``x.py`` or a package folder. The hash is
    taken over the entry module with line endings normalized to ``\\n``
    and a leading UTF-8 BOM stripped, so a hand-installed copy whose
    endings were converted (``\\n`` -> ``\\r\\n`` by a Windows editor, a
    zip tool, or ``Path.write_text`` on Windows) still counts as the
    same extension (#764)."""
    def digest(file: Path) -> str | None:
        try:
            data = file.read_bytes()
        except OSError:
            return None
        if data.startswith(b"\xef\xbb\xbf"):
            data = data[len(b"\xef\xbb\xbf"):]
        data = data.replace(b"\r\n", b"\n").replace(b"\r", b"\n")
        return hashlib.sha256(data).hexdigest()
    if os.path.isfile(path):
        return digest(path), frozenset()
    modules = frozenset(
        p.relative_to(path).as_posix() for p in path.rglob("*.py")
        if "__pycache__" not in p.parts and p.name != "__init__.py")
    return digest(path / "__init__.py"), modules


def retired_extensions(catalog_ids: Iterable[str]) -> list[Path]:
    """Folders the manager installed whose id the catalog no longer lists —
    renamed or withdrawn since. The catalog has no card for them, so the
    manager lists them on their own to disable or uninstall."""
    known = set(catalog_ids)
    try:
        candidates = sorted(user_plugins_dir().iterdir())
    except OSError:
        return []
    return [path for path in candidates
            if path.name not in known and not path.name.startswith(("_", "."))
            and _ID_RE.fullmatch(path.name) and installed_info(path.name)]


def manual_copies(ident: str, package: Path,
                  catalog_ids: Iterable[str] | None = None) -> list[Path]:
    """Plugins installed by hand that look like ``package`` under another
    name — OpenTrace used to be unpacked as ``arquitetura_parametrica``,
    and installing it from the catalog as ``opentrace_bim`` then loaded it
    twice. The same entry module, or most of the same module files (an
    older or newer version of it), counts as a copy. With ``catalog_ids``,
    a folder the manager installed under an id the catalog no longer lists
    counts too: it is the same extension under its old name."""
    entry, modules = _python_fingerprint(package)
    found = []
    try:
        candidates = sorted(user_plugins_dir().iterdir())
    except OSError:
        return []
    retired_paths = (set() if catalog_ids is None
                     else set(retired_extensions(catalog_ids)))
    for path in candidates:
        if (path.name.startswith(("_", ".")) or path.is_symlink()
                or path.name in (ident, f"{ident}.py")):
            continue
        if os.path.isdir(path):
            managed = os.path.isfile(path / "extension.json")
            if ((managed and path not in retired_paths)
                    or not os.path.isfile(path / "__init__.py")):
                continue
        elif path.suffix != ".py":
            continue
        other_entry, other_modules = _python_fingerprint(path)
        same_entry = entry is not None and entry == other_entry
        shared = len(modules & other_modules)
        similar = (len(modules) >= 3 and len(other_modules) >= 3
                   and shared / len(modules | other_modules) >= 0.6)
        if same_entry or similar:
            found.append(path)
    return found


def _set_aside(path: Path) -> Path:
    """Rename a hand-installed copy so the loader skips it (dot names are
    never loaded) — kept, not deleted, so it can be put back."""
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    target = path.with_name(f".{path.name}.manual-{stamp}")
    path.replace(target)
    return target


def example_extension_files() -> list[tuple[Path, str, str]]:
    """``(path, title, blurb)`` of each extension shipped with the app in
    ``examples/extensions`` — never loaded on their own: what only some
    need stays out of the core, and the manager installs it on request."""
    return [(path, title, blurb)
            for path, title, blurb, _tagline in _example_entries()]


def _example_entries() -> list[tuple[Path, str, str, str]]:
    """``(path, title, blurb, tagline)``: the tagline is what the first
    docstring line says after the title («Windowizer — parametric windows
    from selected faces.»), the card's one-line summary."""
    import ast
    from core.paths import app_root
    folder = app_root() / "examples" / "extensions"
    out = []
    # A single ``x.py`` or a package ``x/__init__.py`` — a bigger
    # extension (CAM, PR #132) is a folder, and the loader takes both.
    try:
        entries = sorted(folder.iterdir())
    except OSError:
        entries = []
    for path in entries:
        if path.suffix == ".py" and os.path.isfile(path):
            src = path
        elif os.path.isfile(path / "__init__.py"):
            src = path / "__init__.py"
        else:
            continue
        try:
            doc = ast.get_docstring(ast.parse(src.read_text("utf-8"))) or ""
        except (OSError, SyntaxError, ValueError):
            doc = ""
        first, _, rest = doc.partition("\n")
        title, _, tagline = first.partition(" — ")
        title = title.strip() or path.stem
        blurb = rest.strip().split("\n\n")[0].replace("\n", " ")
        tagline = tagline.strip()
        tagline = (tagline[:1].upper() + tagline[1:]) if tagline else blurb
        out.append((path, title, blurb, tagline))
    return out


def _example_screenshot(path: Path) -> str | None:
    """The preview shipped beside an example: ``windowizer.png`` next to
    ``windowizer.py``, or ``screenshot.png`` inside a package."""
    folder, stem = ((path, "screenshot") if path.is_dir()
                    else (path.parent, path.stem))
    for suffix in (".png", ".jpg", ".jpeg", ".webp"):
        image = folder / f"{stem}{suffix}"
        if image.is_file():
            return str(image)
    return None


def _bundle_digest(path: Path) -> str:
    """SHA-256 of a bundled extension: the file, or every file of the
    package in a fixed order — it changes when an update of IngeTrazo
    brings a new version, so the manager offers to update the copy."""
    h = hashlib.sha256()
    if path.is_file():
        h.update(path.read_bytes())
        return h.hexdigest()
    for file in sorted(p for p in path.rglob("*") if p.is_file()
                       and "__pycache__" not in p.parts
                       and p.suffix != ".pyc"):
        h.update(file.relative_to(path).as_posix().encode())
        h.update(b"\0")
        h.update(file.read_bytes())
    return h.hexdigest()


def bundled_extensions() -> list[Extension]:
    """The extensions shipped with IngeTrazo, as manager entries: installed
    from the local copy, managed like a catalog one from then on (update,
    disable, uninstall). A catalog entry with the same id wins over it."""
    from core.i18n import current_language, tr
    from core.version import __version__
    lang = current_language().lower().replace("_", "-").split("-", 1)[0]
    out = []
    for path, title, _blurb, tagline in _example_entries():
        ident = path.stem if path.suffix == ".py" else path.name
        try:
            digest = _bundle_digest(path)
        except OSError:
            continue
        out.append(Extension(
            id=ident, version=__version__, author="IngeTrazo", license="",
            repository="", download="", sha256=digest,
            minimum_version=__version__, name={"en": title},
            summary={"en": tagline, lang: tr(tagline)}, tags=(),
            screenshot=_example_screenshot(path), bundled=str(path)))
    return out


def _unreadable(path: Path) -> bool:
    try:
        os.listdir(path)
    except OSError:
        return True
    return False


def hand_installed_plugins() -> list[Path]:
    """Plugins in the user folder that the manager did not install: a
    package folder without ``extension.json`` or a loose ``x.py``. Until
    0.5.8 copying the folder by hand was the only way to install one, so
    every extension a user had then shows up here. A folder this user cannot
    read counts too, whoever put it there: nothing else can be said about
    it, and setting it aside is a rename in the user's own folder, which
    works and is the way out without administrator rights (#1152)."""
    try:
        candidates = sorted(user_plugins_dir().iterdir())
    except OSError:
        return []
    found = []
    for path in candidates:
        if path.name.startswith(("_", ".")):
            continue                      # __pycache__, set-aside copies
        if os.path.isdir(path):
            if not _unreadable(path) and (
                    os.path.isfile(path / "extension.json")
                    or not os.path.isfile(path / "__init__.py")):
                continue
        elif path.suffix != ".py":
            continue
        found.append(path)
    return found


def hand_installed_ident(path: Path) -> str:
    """The plugin name the loader knows a hand-installed copy by."""
    return path.stem if path.suffix == ".py" else path.name


def remove_hand_installed(path: Path) -> Path:
    """Uninstall a hand-installed plugin by setting it aside — renamed
    with a dot in front, in the same folder, never deleted: the manager
    did not put it there, so it does not destroy it. Returns the new
    path; the loader skips dot names from the next start."""
    root = user_plugins_dir()
    if path.parent != root or path not in hand_installed_plugins():
        raise ExtensionManagerError(
            f"{path.name!r} is not a plugin installed by hand.")
    return _set_aside(path)


def replace_hand_installed(extension: Extension,
                           confirm_manual_copies=None,
                           catalog_ids: Iterable[str] | None = None,
                           downloaded_data: bytes | None = None,
                           ) -> list[Path]:
    """Install ``extension`` from the catalog over a copy installed by
    hand under the same name: the copy is set aside first, then the
    catalog version installs as a managed one. If the install fails, the
    copy is put back where it was. Returns where the copy went."""
    root = user_plugins_dir()
    own = [p for p in hand_installed_plugins()
           if hand_installed_ident(p) == extension.id and p.parent == root]
    moved = [(p, _set_aside(p)) for p in own]
    try:
        install_extension(extension, confirm_manual_copies, catalog_ids,
                          downloaded_data)
    except Exception:
        for original, aside in reversed(moved):
            try:
                aside.replace(original)
            except OSError:
                logging.getLogger("ingetrazo.extensions").warning(
                    "could not put back %s as %s", aside, original,
                    exc_info=True)
        raise
    return [aside for _original, aside in moved]


def install_extension(extension: Extension,
                      confirm_manual_copies=None,
                      catalog_ids: Iterable[str] | None = None,
                      downloaded_data: bytes | None = None) -> None:
    """Download, verify and atomically install an extension or its update.

    If the same extension is already installed by hand under another name,
    ``confirm_manual_copies(paths)`` decides: True sets those copies aside
    (renamed, not deleted) and installs; False — or no callback — installs
    nothing, so the extension never loads twice. ``catalog_ids`` lets a
    managed copy under an id the catalog dropped count as such a copy.
    ``downloaded_data`` lets an asynchronous caller supply the downloaded
    bytes; they are still checked against the catalog checksum."""
    if not compatible_with_current(extension):
        raise ExtensionManagerError(
            f"{extension.id!r} requires IngeTrazo "
            f"{extension.minimum_version} or later.")
    target, managed = _managed_target(extension.id)
    if not managed:
        raise ExtensionManagerError(
            f"A plugin named {extension.id!r} already exists and is not "
            "managed by the extension manager.")
    local_source = bool(extension.local_path)
    source_path = (Path(extension.bundled) if extension.bundled else
                   Path(extension.local_path) if extension.local_path else None)
    if source_path is not None:
        if not source_path.exists():
            raise ExtensionManagerError(
                f"Source package for {extension.id!r} is no longer available.")
        if local_source:
            digest = _local_bundle_digest(source_path)
            if digest != extension.sha256:
                raise ExtensionManagerError(
                    f"Local source for {extension.id!r} changed; refresh "
                    "the catalog before installing.")
        archive_data = (source_path.read_bytes()
                        if source_path.is_file() else None)
    elif downloaded_data is not None:
        archive_data = downloaded_data
        if len(archive_data) > MAX_DOWNLOAD_BYTES:
            raise ExtensionManagerError("The downloaded file is too large.")
        digest = hashlib.sha256(archive_data).hexdigest()
        if digest != extension.sha256:
            raise ExtensionManagerError(
                f"Checksum mismatch for {extension.id!r}; nothing was "
                "installed.")
    else:
        archive_data = _get(extension.download, MAX_DOWNLOAD_BYTES)
        digest = hashlib.sha256(archive_data).hexdigest()
        if digest != extension.sha256:
            raise ExtensionManagerError(
                f"Checksum mismatch for {extension.id!r}; nothing was "
                "installed.")

    root = user_plugins_dir()
    root.mkdir(parents=True, exist_ok=True)
    keep_disabled = (target.is_dir()
                     and (target / ".disabled").is_file())
    # Not tempfile.mkdtemp: its 0o700 becomes, on Windows since Python 3.12.4,
    # a private ACL that admits only SYSTEM, the Administrators and the
    # owner — and this folder IS the installed extension. From a run as
    # administrator the owner is the Administrators group, so the same user
    # running normally later could not read it (#1152). A plain mkdir
    # inherits the permissions of the user's plugin folder.
    stage = root / f".{extension.id}-{uuid.uuid4().hex}"
    stage.mkdir()
    backup = root / f".{extension.id}-backup-{uuid.uuid4().hex}"
    try:
        if archive_data is None:            # a bundled package folder
            shutil.copytree(source_path, stage, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns(
                                "__pycache__", "*.pyc"))
            is_zip = False
        else:
            is_zip = zipfile.is_zipfile(io.BytesIO(archive_data))
        if (urllib.parse.urlsplit(extension.download).path.lower().endswith(
                ".zip") and not is_zip):
            raise ExtensionManagerError(
                f"{extension.id!r} did not download a valid ZIP package.")
        if is_zip:
            _extract_plugin_zip(archive_data, stage, extension.id)
        elif archive_data is not None:
            if not archive_data or b"\x00" in archive_data:
                raise ExtensionManagerError(
                    f"{extension.id!r} is not a Python extension file.")
            (stage / "__init__.py").write_bytes(archive_data)
        copies = manual_copies(extension.id, stage, catalog_ids)
        if copies:
            if (confirm_manual_copies is None
                    or not confirm_manual_copies(copies)):
                raise ExtensionManagerError(
                    f"{extension.id!r} is already installed by hand in "
                    + ", ".join(p.name for p in copies)
                    + "; nothing was installed.")
            for path in copies:
                _set_aside(path)
        metadata = {
            "id": extension.id,
            "version": extension.version,
            "sha256": extension.sha256,
            "download": extension.download,
        }
        if extension.source is not None:
            metadata["source"] = extension.source
        (stage / "extension.json").write_text(
            json.dumps(metadata, indent=2) + "\n", encoding="utf-8")
        if keep_disabled:
            (stage / ".disabled").write_text("", encoding="utf-8")
        if target.exists():
            target.replace(backup)
        try:
            stage.replace(target)
        except OSError:
            if backup.exists() and not target.exists():
                backup.replace(target)
            raise
        if backup.exists():
            try:
                shutil.rmtree(backup)
            except OSError:
                logging.getLogger("ingetrazo.extensions").warning(
                    "could not remove replaced extension backup %s",
                    backup, exc_info=True)
    except Exception:
        if stage.exists():
            shutil.rmtree(stage, ignore_errors=True)
        raise


def _extract_plugin_zip(data: bytes, stage: Path, ident: str) -> None:
    try:
        archive = zipfile.ZipFile(io.BytesIO(data))
    except (OSError, zipfile.BadZipFile) as exc:
        raise ExtensionManagerError("The extension ZIP file is invalid.") from exc
    with archive:
        members = [info for info in archive.infolist()
                   if not info.is_dir()
                   and not info.filename.startswith("__MACOSX/")]
        if len(members) > MAX_ARCHIVE_FILES:
            raise ExtensionManagerError("The extension archive has too many files.")
        total_size = 0
        normalized = []
        for info in members:
            name = info.filename
            path = PurePosixPath(name)
            mode = info.external_attr >> 16
            # ":" never appears in a real package; on Windows «C:x» is a
            # drive-relative path and «a.py:s» an alternate data stream,
            # both of which can land outside the stage directory.
            if ("\\" in name or ":" in name or path.is_absolute()
                    or any(part in ("", ".", "..") for part in path.parts)
                    or stat.S_ISLNK(mode)):
                raise ExtensionManagerError(
                    "The extension archive contains an unsafe path.")
            total_size += info.file_size
            if total_size > MAX_EXTRACTED_BYTES:
                raise ExtensionManagerError(
                    "The unpacked extension is too large.")
            normalized.append((info, path))

        init_files = [(info, path) for info, path in normalized
                      if path.name == "__init__.py"]
        if init_files:
            min_depth = min(len(path.parent.parts) for _info, path in init_files)
            roots = {path.parent for _info, path in init_files
                     if len(path.parent.parts) == min_depth}
            if len(roots) > 1:
                matching = [root for root in roots if root.name == ident]
                if len(matching) != 1:
                    raise ExtensionManagerError(
                        "The ZIP contains multiple top-level plugin packages.")
                source_root = matching[0]
            else:
                source_root = next(iter(roots))
            selected = [(info, path) for info, path in normalized
                        if path.is_relative_to(source_root)]
            _copy_archive_members(archive, selected, source_root, stage)
            return

        modules = [(info, path) for info, path in normalized
                   if path.suffix == ".py"]
        primary = [(info, path) for info, path in modules
                   if path.name == f"{ident}.py"]
        if len(primary) != 1:
            raise ExtensionManagerError(
                "The ZIP must contain one plugin package or a Python file "
                f"named {ident}.py.")
        info, path = primary[0]
        source_root = path.parent
        selected = [(member, member_path) for member, member_path in normalized
                    if member_path.is_relative_to(source_root)]
        for member, member_path in selected:
            relative = member_path.relative_to(source_root)
            destination = stage / relative
            destination.parent.mkdir(parents=True, exist_ok=True)
            destination.write_bytes(archive.read(member))
        (stage / path.name).replace(stage / "__init__.py")


def _copy_archive_members(archive, selected, source_root: PurePosixPath,
                          stage: Path) -> None:
    for info, path in selected:
        relative = path.relative_to(source_root)
        if not relative.parts:
            continue
        destination = stage.joinpath(*relative.parts)
        destination.parent.mkdir(parents=True, exist_ok=True)
        destination.write_bytes(archive.read(info))


def set_extension_enabled(ident: str, enabled: bool) -> None:
    target, managed = _managed_target(ident)
    if not managed or not target.is_dir():
        raise ExtensionManagerError(
            f"{ident!r} is not installed by the extension manager.")
    marker = target / ".disabled"
    if enabled:
        marker.unlink(missing_ok=True)
    else:
        marker.write_text("", encoding="utf-8")


def is_extension_enabled(ident: str) -> bool:
    target, managed = _managed_target(ident)
    return managed and target.is_dir() and not (target / ".disabled").exists()


def compatible_with_current(extension: Extension) -> bool:
    def parts(value):
        match = re.match(r"^\s*(\d+(?:\.\d+)*)", value)
        return tuple(map(int, match.group(1).split("."))) if match else None
    required, current = parts(extension.minimum_version), parts(__version__)
    if required is None or current is None:
        return False
    width = max(len(required), len(current))
    return required + (0,) * (width - len(required)) <= \
        current + (0,) * (width - len(current))


def tested_version_is_old(extension: Extension) -> bool:
    """True when tested metadata trails this app by two minor releases."""
    tested = re.match(r"^\s*(\d+)\.(\d+)", extension.minimum_version)
    current = re.match(r"^\s*(\d+)\.(\d+)", __version__)
    if not tested or not current:
        return False
    tested_major, tested_minor = map(int, tested.groups())
    current_major, current_minor = map(int, current.groups())
    return tested_major < current_major or (
        tested_major == current_major and current_minor - tested_minor >= 2)


#: Extensions that ship with IngeTrazo and come installed from the start —
#: once: an uninstall is remembered and never undone (Marco, 13-12: En vivo
#: «que venga instalada por defecto», removable like any other).
DEFAULT_INSTALLED = ("en_vivo",)


def install_default_extensions(settings=None) -> list[str]:
    """Install each of :data:`DEFAULT_INSTALLED` that was never offered on
    this profile, from the copy shipped with the app. Returns the ids
    installed now. A failure installs nothing and is retried next start."""
    from PySide6.QtCore import QSettings
    st = settings if settings is not None else QSettings()
    raw = st.value("extensions/default_installed", []) or []
    # An INI file gives one stored id back as a plain string.
    done = {raw} if isinstance(raw, str) else {str(x) for x in raw if x}
    wanted = [i for i in DEFAULT_INSTALLED if i not in done]
    if not wanted:
        return []
    shipped = {e.id: e for e in bundled_extensions()}
    now = []
    for ident in wanted:
        ext = shipped.get(ident)
        if ext is None:
            continue
        try:
            if installed_info(ident) is None:
                install_extension(ext)
                now.append(ident)
        except Exception:  # noqa: BLE001 — never stop the app's start
            logging.getLogger("ingetrazo.extensions").warning(
                "could not install %s by default", ident, exc_info=True)
            continue
        done.add(ident)
    st.setValue("extensions/default_installed", sorted(done))
    return now
