# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Get Blender with one click, for people who do not have it.

Render Studio needs Blender. Asking people to find it on blender.org,
install it and point IngeTrazo at it is the part users complain about
(issue #1919 of IngeTrazo). This downloads the official build from download.blender.org
into IngeTrazo's own data folder, checks it against the SHA-256 that Blender
publishes next to it, and unpacks it there: nothing is installed system-wide,
no administrator rights, and removing the folder removes it.

Qt-free on purpose (the dialog is ``render_studio/blender_download_box.py``): stdlib
only, a progress callback and a cancel callback.

Windows (zip) and Linux (tar.xz) are unpacked; macOS mounts the .dmg with
``hdiutil`` and copies Blender.app. Flatpak and Snap are left out: the first
cannot start programs of its own data folder from the host, the second cannot
run other programs at all.
"""
from __future__ import annotations

import hashlib
import os
import platform
import shutil
import subprocess
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path
from typing import Callable, Optional

#: The Blender that is downloaded: an LTS (the Render tabs need 4.2 or newer),
#: pinned so everybody renders with the same one.
BLENDER_VERSION = "4.5.17"
BASE_URL = "https://download.blender.org/release/Blender{series}/"
#: Approximate size, for the button: the real one is read from the server.
APPROX_MB = 400

USER_AGENT = "IngeTrazo-Blender-Download"
CHUNK = 1 << 20


class DownloadError(Exception):
    """Anything that stopped the download; the text is for the user."""


class Cancelled(DownloadError):
    pass


def _series(version: str = BLENDER_VERSION) -> str:
    return ".".join(version.split(".")[:2])


def asset_name(version: str = BLENDER_VERSION, plat: str | None = None,
               machine: str | None = None) -> Optional[str]:
    """The file to download for this machine, or None if there is none."""
    plat = plat or sys.platform
    machine = (machine or platform.machine()).lower()
    arm = machine in ("arm64", "aarch64")
    if plat.startswith("win"):
        return f"blender-{version}-windows-{'arm64' if arm else 'x64'}.zip"
    if plat == "darwin":
        return f"blender-{version}-macos-{'arm64' if arm else 'x64'}.dmg"
    if plat.startswith("linux") and not arm:
        return f"blender-{version}-linux-x64.tar.xz"
    return None


def supported() -> bool:
    """Whether this IngeTrazo can fetch Blender itself."""
    if os.environ.get("SNAP") or Path("/.flatpak-info").exists():
        return False
    return asset_name() is not None


def install_root() -> Path:
    """Where the downloaded Blender lives (never the install folder)."""
    home = Path.home()
    if sys.platform.startswith("win"):
        base = os.environ.get("LOCALAPPDATA") or str(home / "AppData" / "Local")
        return Path(base) / "IngeTrazo" / "blender"
    if sys.platform == "darwin":
        return home / "Library" / "Application Support" / "IngeTrazo" / "blender"
    data = os.environ.get("XDG_DATA_HOME") or str(home / ".local" / "share")
    return Path(data) / "ingetrazo" / "blender"


def _executable_in(folder: Path) -> Optional[Path]:
    if sys.platform.startswith("win"):
        exe = folder / "blender.exe"
    elif sys.platform == "darwin":
        exe = folder / "Blender.app" / "Contents" / "MacOS" / "Blender"
    else:
        exe = folder / "blender"
    return exe if exe.is_file() else None


def installed_executable(root: Path | None = None) -> Optional[str]:
    """The downloaded Blender's program (the newest folder), or None."""
    root = root or install_root()
    if not root.is_dir():
        return None
    for folder in sorted((d for d in root.iterdir()
                          if d.is_dir() and not d.name.startswith(".")),
                         key=lambda d: d.name, reverse=True):
        exe = _executable_in(folder)
        if exe is not None:
            return str(exe)
    return None


# ---- Download ---------------------------------------------------------------

Progress = Callable[[int, int], None]


def _open(url: str, timeout: float = 30.0):
    req = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
    try:
        return urllib.request.urlopen(req, timeout=timeout)
    except Exception as exc:  # noqa: BLE001 — offline, proxy, 404…
        raise DownloadError(f"Could not reach blender.org ({exc}).") from exc


def expected_sha256(name: str, version: str = BLENDER_VERSION) -> str:
    """The checksum Blender publishes for ``name``."""
    url = BASE_URL.format(series=_series(version)) + f"blender-{version}.sha256"
    with _open(url) as r:
        text = r.read().decode("utf-8", "replace")
    for line in text.splitlines():
        parts = line.split()
        if len(parts) == 2 and parts[1].lstrip("*") == name:
            return parts[0].lower()
    raise DownloadError(f"blender.org does not list a checksum for {name}.")


def _fetch(url: str, dest: Path, progress: Progress | None,
           cancelled: Callable[[], bool] | None) -> str:
    """Download ``url`` to ``dest``; returns its SHA-256."""
    digest = hashlib.sha256()
    with _open(url) as r, open(dest, "wb") as out:
        total = int(r.headers.get("Content-Length") or 0)
        done = 0
        while True:
            if cancelled and cancelled():
                raise Cancelled("Cancelled.")
            try:
                chunk = r.read(CHUNK)
            except Exception as exc:  # noqa: BLE001 — connection dropped
                raise DownloadError(f"The download was interrupted ({exc}).") from exc
            if not chunk:
                break
            out.write(chunk)
            digest.update(chunk)
            done += len(chunk)
            if progress:
                progress(done, total)
    return digest.hexdigest()


# ---- Unpack -----------------------------------------------------------------

def _inside(base: Path, target: Path) -> bool:
    try:
        target.resolve().relative_to(base.resolve())
        return True
    except ValueError:
        return False


def _unpack_zip(archive: Path, dest: Path) -> None:
    with zipfile.ZipFile(archive) as z:
        for m in z.infolist():
            if not _inside(dest, dest / m.filename):
                raise DownloadError("The archive has an unsafe path.")
        z.extractall(dest)


def _unpack_tar(archive: Path, dest: Path) -> None:
    with tarfile.open(archive, "r:xz") as t:
        members = t.getmembers()
        for m in members:
            if not _inside(dest, dest / m.name) or m.islnk() or (
                    m.issym() and not _inside(dest, (dest / m.name).parent / m.linkname)):
                raise DownloadError("The archive has an unsafe path.")
        t.extractall(dest, members=members)


def _unpack_dmg(archive: Path, dest: Path) -> None:
    mount = Path(tempfile.mkdtemp(prefix="blender-dmg-"))
    try:
        r = subprocess.run(["hdiutil", "attach", "-nobrowse", "-readonly",
                            "-noverify", "-mountpoint", str(mount), str(archive)],
                           capture_output=True, text=True)
        if r.returncode != 0:
            raise DownloadError("macOS could not open the Blender disk image.")
        try:
            app = next(mount.glob("Blender*.app"), None)
            if app is None:
                raise DownloadError("The disk image has no Blender.app.")
            r = subprocess.run(["ditto", str(app), str(dest / "Blender.app")],
                               capture_output=True, text=True)
            if r.returncode != 0:
                raise DownloadError("Blender could not be copied.")
        finally:
            subprocess.run(["hdiutil", "detach", "-force", str(mount)],
                           capture_output=True)
    finally:
        shutil.rmtree(mount, ignore_errors=True)


def _single_child(folder: Path) -> Path:
    """The archives hold one ``blender-<version>-<os>`` folder."""
    kids = [d for d in folder.iterdir() if d.is_dir()]
    return kids[0] if len(kids) == 1 and _executable_in(kids[0]) is not None else folder


def download_blender(progress: Progress | None = None,
                     cancelled: Callable[[], bool] | None = None,
                     version: str = BLENDER_VERSION) -> str:
    """Download, verify and unpack Blender; returns the path of its program.

    Raises :class:`DownloadError` (or :class:`Cancelled`) with a message
    fit to show. An earlier complete download is reused."""
    name = asset_name(version)
    if name is None or not supported():
        raise DownloadError("This IngeTrazo cannot download Blender itself.")
    root = install_root()
    final = root / name.rsplit(".", 2 if name.endswith(".tar.xz") else 1)[0]
    exe = _executable_in(final)
    if exe is not None:
        return str(exe)
    root.mkdir(parents=True, exist_ok=True)
    work = Path(tempfile.mkdtemp(prefix=".download-", dir=root))
    try:
        want = expected_sha256(name, version)
        archive = work / name
        got = _fetch(BASE_URL.format(series=_series(version)) + name, archive,
                     progress, cancelled)
        if got != want:
            raise DownloadError("The file arrived damaged (checksum mismatch). "
                                "Try again.")
        if progress:
            progress(-1, -1)                    # "unpacking…"
        staging = work / "unpacked"
        staging.mkdir()
        try:
            if name.endswith(".zip"):
                _unpack_zip(archive, staging)
            elif name.endswith(".tar.xz"):
                _unpack_tar(archive, staging)
            else:
                _unpack_dmg(archive, staging)
        except (zipfile.BadZipFile, tarfile.TarError, OSError) as exc:
            raise DownloadError(f"Blender could not be unpacked ({exc}).") from exc
        src = _single_child(staging)
        if _executable_in(src) is None:
            raise DownloadError("The download does not contain Blender.")
        if final.exists():
            shutil.rmtree(final, ignore_errors=True)
        src.replace(final)
        if sys.platform != "win32":
            exe = _executable_in(final)
            if exe is not None:
                exe.chmod(exe.stat().st_mode | 0o111)
        exe = _executable_in(final)
        if exe is None:
            raise DownloadError("The download does not contain Blender.")
        return str(exe)
    except OSError as exc:
        raise DownloadError(f"Could not save Blender ({exc}).") from exc
    finally:
        shutil.rmtree(work, ignore_errors=True)
