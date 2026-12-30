# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A comma or a point is the decimal mark in every number field, whatever the
system writes: «0,25» was read as 25 where the point is the mark."""
import pytest
from PySide6.QtCore import QLocale, Qt
from PySide6.QtTest import QTest
from PySide6.QtWidgets import QApplication, QDoubleSpinBox, QSpinBox

from views.shortcuts import resolve_shortcut_clashes


@pytest.fixture
def field():
    resolve_shortcut_clashes()
    box = QDoubleSpinBox()
    box.setRange(0.0, 5000.0)
    box.setDecimals(3)
    box.show()
    yield box
    box.close()
    box.deleteLater()


@pytest.mark.parametrize("locale", ["en_US", "es_PE", "es_ES", "de_DE", "C"])
@pytest.mark.parametrize("typed", ["0,25", "0.25"])
@pytest.mark.parametrize("into", ["box", "line"])
def test_both_marks_are_decimal(field, locale, typed, into):
    field.setLocale(QLocale(locale))
    field.selectAll()
    target = field if into == "box" else field.lineEdit()
    QTest.keyClicks(target, typed)
    QTest.keyClick(target, Qt.Key_Return)
    assert field.value() == pytest.approx(0.25)


def test_the_box_of_a_number_dialog_too():
    from PySide6.QtWidgets import QInputDialog
    resolve_shortcut_clashes()
    d = QInputDialog()
    d.setLocale(QLocale("en_US"))
    d.setInputMode(QInputDialog.DoubleInput)
    d.setDoubleDecimals(3)
    d.setDoubleRange(0.01, 100.0)
    d.setDoubleValue(0.4)
    d.show()
    box = d.findChild(QDoubleSpinBox)
    box.selectAll()
    QTest.keyClicks(box, "0,25")
    assert d.doubleValue() == pytest.approx(0.25)
    d.close()
    d.deleteLater()


def test_whole_numbers_and_text_are_left_alone():
    from PySide6.QtWidgets import QLineEdit
    resolve_shortcut_clashes()
    line, whole = QLineEdit(), QSpinBox()
    QTest.keyClicks(line, "a,b.c")
    assert line.text() == "a,b.c"
    whole.setRange(0, 99)
    whole.selectAll()
    QTest.keyClicks(whole, "12")
    assert whole.value() == 12
    for w in (line, whole):
        w.deleteLater()
    QApplication.processEvents()
