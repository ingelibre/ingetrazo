"""The PySide6 floor in requirements.txt is a release the engine runs on (#1728).

The engine copies vectors with ``QVector3D(QVector3D)`` in hundreds of places.
PySide6 binds that copy constructor only from 6.9.0; with 6.8.0.2, which pip
picks on Linux arm64 with glibc 2.36, IngeTrazo stopped at start with a
TypeError in ``Vertex.__init__``.
"""

import re
from pathlib import Path

from PySide6.QtGui import QVector3D

ROOT = Path(__file__).resolve().parent.parent

#: First PySide6 release whose QtGui binds QVector3D(QVector3D).
FIRST_WITH_COPY_CONSTRUCTOR = (6, 9)


def _pyside_floors():
    text = (ROOT / "requirements.txt").read_text(encoding="utf-8")
    floors = []
    for line in text.splitlines():
        line = line.split("#", 1)[0].strip()
        if not line.startswith("PySide6"):
            continue
        spec = line.split(";", 1)[0]
        m = (re.search(r">=\s*([\d.]+)", spec)
             or re.search(r"==\s*([\d.]+)", spec))
        assert m, f"PySide6 line without a lower bound: {line!r}"
        floors.append(tuple(int(p) for p in m.group(1).split(".")[:2]))
    return floors


def test_requirements_floor_has_the_copy_constructor():
    floors = _pyside_floors()
    assert floors, "requirements.txt names no PySide6"
    for floor in floors:
        assert floor >= FIRST_WITH_COPY_CONSTRUCTOR, (
            f"PySide6 {floor} lacks QVector3D(QVector3D); IngeTrazo "
            "would not start with it (#1728)")


def test_qvector3d_copy_constructor_copies():
    a = QVector3D(1.0, 2.0, 3.0)
    b = QVector3D(a)
    b.setX(9.0)
    assert (a.x(), a.y(), a.z()) == (1.0, 2.0, 3.0)
    assert (b.x(), b.y(), b.z()) == (9.0, 2.0, 3.0)
