#!/usr/bin/env python3
# SPDX-License-Identifier: GPL-3.0-or-later
"""Build the zip of each package extension that ships inside IngeTrazo and
is also offered by the extension catalog (En vivo): one folder with its
files, fixed dates and order, so the same files always give the same
sha256. Run it after changing one, and update the catalog entry's sha256.

    python3 examples/catalog/hacer_zips.py
"""
from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
PACKAGES = ("en_vivo", "recorrido_grupo")


def files_of(folder: Path) -> list[Path]:
    return sorted(p for p in folder.rglob("*") if p.is_file()
                  and "__pycache__" not in p.parts and p.suffix != ".pyc")


def build(ident: str) -> Path:
    folder = ROOT / "examples" / "extensions" / ident
    out = Path(__file__).resolve().parent / f"{ident}.zip"
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files_of(folder):
            info = zipfile.ZipInfo(f"{ident}/{f.relative_to(folder).as_posix()}",
                                   date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            info.compress_type = zipfile.ZIP_DEFLATED
            z.writestr(info, f.read_bytes())
    return out


if __name__ == "__main__":
    for ident in PACKAGES:
        path = build(ident)
        print(path.name, hashlib.sha256(path.read_bytes()).hexdigest())
    sys.exit(0)
