# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""#83: the wheel zooms the sheet toward the cursor, as in the model, and
Ctrl+wheel scrolls it. Preferences ▸ Navigation ▸ Mouse gives back the old
way round, and «Invert mouse wheel zoom» turns the sheet's zoom too."""
from __future__ import annotations

import json
import os
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QPoint, QPointF, QSettings, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtWidgets import QApplication, QWidget  # noqa: E402

from tests.test_composer_canvas import _FakeViewport  # noqa: E402
from views.composer import ComposerWindow  # noqa: E402

_app = QApplication.instance() or QApplication([])


def _settle(ms=300):
    """Let the first «fit the page» pass of a newly shown composer run."""
    from PySide6.QtCore import QEventLoop, QTimer
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()

_TEXTS = ("Mouse wheel zooms the sheet (Ctrl + wheel scrolls)",
          "In the Sheet Composer, as in the model. Untick it to scroll the "
          "sheet with the wheel and zoom with Ctrl + wheel, as before.")


@pytest.fixture
def view():
    st = QSettings()
    saved = {k: st.value(k) for k in ("nav/sheet_wheel_zooms",
                                      "nav/invert_wheel")}
    st.remove("nav/sheet_wheel_zooms")
    st.setValue("nav/invert_wheel", "0")
    host = QWidget()
    host.viewport = _FakeViewport()
    comp = ComposerWindow(host)
    comp.resize(900, 700)
    comp.render_frame = lambda frame, **_k: None
    comp.show()
    _settle()
    v = comp._view
    v.scale(3, 3)                       # room to scroll both ways
    _settle(50)
    yield v
    comp.close()
    for k, val in saved.items():
        if val is None:
            st.remove(k)
        else:
            st.setValue(k, val)


def _wheel(v, delta, modifiers=Qt.NoModifier):
    vp = v.viewport()
    pos = vp.rect().center()
    event = QWheelEvent(QPointF(pos), QPointF(vp.mapToGlobal(pos)), QPoint(),
                        QPoint(0, delta), Qt.NoButton, modifiers,
                        Qt.ScrollPhase.NoScrollPhase, False)
    QApplication.sendEvent(vp, event)
    QApplication.processEvents()


def _state(v):
    return v.transform().m11(), v.verticalScrollBar().value()


def test_the_wheel_zooms_toward_the_cursor(view):
    vp = view.viewport()
    under = view.mapToScene(vp.rect().center())
    scale, _ = _state(view)
    _wheel(view, 120)
    assert view.transform().m11() == pytest.approx(scale * 1.25)
    after = view.mapToScene(vp.rect().center())
    assert abs(after.x() - under.x()) < 1.0 and abs(after.y() - under.y()) < 1.0
    _wheel(view, -120)
    assert view.transform().m11() == pytest.approx(scale)


def test_ctrl_wheel_scrolls(view):
    scale, top = _state(view)
    _wheel(view, -120, Qt.ControlModifier)
    s, t = _state(view)
    assert s == pytest.approx(scale) and t > top


def test_the_old_way_round_is_a_preference(view):
    QSettings().setValue("nav/sheet_wheel_zooms", "0")
    scale, top = _state(view)
    _wheel(view, -120)
    s, t = _state(view)
    assert s == pytest.approx(scale) and t > top
    _wheel(view, 120, Qt.ControlModifier)
    assert view.transform().m11() == pytest.approx(scale * 1.25)


def test_inverted_wheel_turns_the_sheet_zoom_too(view):
    QSettings().setValue("nav/invert_wheel", "1")
    scale, _ = _state(view)
    _wheel(view, 120)
    assert view.transform().m11() == pytest.approx(scale / 1.25)


def test_every_language_has_the_texts():
    for path in sorted(Path("i18n").glob("*.json")):
        table = json.loads(path.read_text(encoding="utf-8"))
        for text in _TEXTS:
            assert table.get(text), (path.name, text)
