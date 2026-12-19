# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Preferences: a wheel notch over a field scrolls the page and leaves the
field alone until it is clicked — the units' decimals changed under the
pointer unnoticed (Marco's test, 13-12)."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

from PySide6.QtCore import QEvent, QPoint, QPointF, Qt  # noqa: E402
from PySide6.QtGui import QWheelEvent  # noqa: E402
from PySide6.QtWidgets import (QAbstractSpinBox, QApplication,  # noqa: E402
                               QComboBox)

from tests.test_preferences_restore_defaults import (_Win,  # noqa: E402,F401
                                                     settings_file)
from views.preferences_dialog import PreferencesDialog  # noqa: E402

_app = QApplication.instance() or QApplication([])


def _wheel(widget):
    ev = QWheelEvent(QPointF(5, 5), QPointF(5, 5), QPoint(0, 0),
                     QPoint(0, -120), Qt.NoButton, Qt.NoModifier,
                     Qt.NoScrollPhase, False)
    QApplication.sendEvent(widget, ev)


def test_every_field_ignores_the_wheel_until_it_has_the_focus(settings_file):
    dlg = PreferencesDialog(_Win())
    fields = (dlg._stack.findChildren(QAbstractSpinBox)
              + dlg._stack.findChildren(QComboBox))
    assert fields
    for f in fields:
        assert f.focusPolicy() == Qt.StrongFocus
    combo = next(c for c in dlg._stack.findChildren(QComboBox)
                 if c.count() > 2 and c.isEnabled())
    combo.setCurrentIndex(0)
    _wheel(combo)
    assert combo.currentIndex() == 0              # untouched without focus
    dlg.close()
