# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A test's main window does not hand its layout to the next test's
(conftest._no_window_layout_left_behind). Closing a window saves its layout
and size; the next window of the run opened with them and, on the offscreen
platform, its 3D view never drew again — the view-buffer tests that ran
after test_material_popup in a batch found nothing in the buffers (05-12).
The two tests below run in this order: the first leaves a layout behind,
the second is the next test."""
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QSettings  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

_app = QApplication.instance() or QApplication([])


def test_a_window_closed_saves_its_layout():
    from views.main_window import MainWindow
    w = MainWindow()
    w.resize(1000, 700)
    w.show()
    _app.processEvents()
    w._saved_version = w.viewport.scene.version
    w.close()
    st = QSettings()
    assert st.value("ui/window_state") is not None      # as for the user
    assert st.value("ui/window_geometry") is not None


def test_the_next_test_opens_with_the_factory_layout_and_a_view_that_draws():
    st = QSettings()
    assert st.value("ui/window_state") is None
    assert st.value("ui/window_geometry") is None
    from PySide6.QtGui import QVector3D as V
    from PySide6.QtTest import QTest
    from views.main_window import MainWindow
    w = MainWindow()
    vp = w.viewport
    try:
        w.show()
        QTest.qWaitForWindowExposed(w)
        _app.processEvents()
        if getattr(vp, "_gl", None) is None or not vp.isValid():
            pytest.skip("no OpenGL context on this platform")
        vp.scene.mesh.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0)])
        vp.scene.version += 1
        vp.repaint()
        _app.processEvents()
        assert vp._faces_count == 3                    # it drew, from them
    finally:
        w._saved_version = vp.scene.version
        w.close()
