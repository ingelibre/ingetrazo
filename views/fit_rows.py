# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Rows of «name | control» that fit the width they are given.

A page of the side tray scrolls only up and down, so a row wider than the
page was simply cut on the right. :class:`FitRows` watches the page's width:
while a row fits, its control stays beside its name; the ones that do not
fit — and only those — put the control on a line of its own below the name,
and come back beside it when there is room again.

It works on the grids as they are built (names in column 0, controls in
column 1), so a row added to one of them fits without doing anything."""
from __future__ import annotations

from PySide6.QtCore import QEvent, QObject
from PySide6.QtWidgets import (QComboBox, QGridLayout, QLayout, QScrollArea,
                               QSizePolicy, QSlider, QWidget)


def min_width(item) -> int:
    """The narrowest a widget or a layout can be laid out."""
    if isinstance(item, QLayout):
        return item.minimumSize().width()
    width = 0
    if item.sizePolicy().horizontalPolicy() != QSizePolicy.Ignored:
        width = item.minimumSizeHint().width()
    if item.minimumWidth() > 0:
        width = item.minimumWidth()
    return min(width, item.maximumWidth())


#: How narrow a list may get, on a line of its own, when even there its
#: longest item does not fit (the open list still shows every item whole).
COMBO_FLOOR = 80
#: The shortest slider track worth dragging.
SLIDER_TRACK = 70


def _widgets(item) -> list:
    """The widgets of a row's control: itself, or those of its layout."""
    if isinstance(item, QLayout):
        widgets = [item.itemAt(i).widget() for i in range(item.count())]
        return [w for w in widgets if w is not None]
    return [item]


def _whole_width(item) -> int:
    """The width that shows a row's control uncut, with its lists' items
    whole and a slider one can drag."""
    width = min_width(item)
    for w in _widgets(item):
        if isinstance(w, QComboBox):
            width += max(0, w.minimumSizeHint().width() - min_width(w))
        elif isinstance(w, QSlider):
            width += max(0, SLIDER_TRACK - min_width(w))
    return width


def _take(grid: QGridLayout, item) -> None:
    if isinstance(item, QLayout):
        grid.removeItem(item)
        item.setParent(None)
    else:
        grid.removeWidget(item)


def _put(grid: QGridLayout, item, line, column, span, align) -> None:
    if isinstance(item, QLayout):
        grid.addLayout(item, line, column, 1, span, align)
    else:
        grid.addWidget(item, line, column, 1, span, align)


class _Row:
    """A name and its control, at line ``line`` of ``grid`` (the line below
    it is kept free for the control)."""

    def __init__(self, grid, line, name, field, align) -> None:
        self.grid = grid
        self.line = line
        self.name = name
        self.field = field
        self.align = align
        self.below = False

    def place(self, below: bool) -> None:
        if below == self.below:
            return
        self.below = below
        _take(self.grid, self.field)
        if below:
            _put(self.grid, self.field, self.line + 1, 0, 2, self.align)
        else:
            _put(self.grid, self.field, self.line, 1, 1, self.align)


class FitRows(QObject):
    """Keeps the rows of a scrolling page inside its width.

    ``groups`` are lists of grids whose name columns line up as if they
    were one table. ``panels`` are widgets of the page with a layout of
    their own and a ``fit_width(width)`` that adapts it."""

    def __init__(self, scroll: QScrollArea, groups, panels=()) -> None:
        super().__init__(scroll)
        self._scroll = scroll
        self._page = scroll.widget()
        self._groups = [(grids, [row for grid in grids
                                 for row in self._spread(grid)])
                        for grids in groups]
        for _grids, rows in self._groups:
            for row in rows:
                for w in _widgets(row.field):
                    if isinstance(w, QComboBox) and w.minimumWidth() == 0:
                        w.setMinimumWidth(COMBO_FLOOR)
        self._panels = list(panels)
        self._measured = {}
        scroll.viewport().installEventFilter(self)
        self._page.installEventFilter(self)
        self.fit()

    @staticmethod
    def _spread(grid: QGridLayout) -> list:
        """Every second line of the grid free, for the controls that go
        below their name; returns the rows that can do so."""
        cells = []
        for index in range(grid.count()):
            item = grid.itemAt(index)
            cells.append((item.widget() or item.layout(), item.alignment(),
                          *grid.getItemPosition(index)))
        lines = {}
        for what, align, line, column, _rows, span in cells:
            _take(grid, what)
            _put(grid, what, line * 2, column, span, align)
            lines.setdefault(line, {})[column] = (what, align, span)
        return [_Row(grid, line * 2, row[0][0], row[1][0], row[1][1])
                for line, row in sorted(lines.items())
                if set(row) == {0, 1} and row[0][2] == row[1][2] == 1]

    def eventFilter(self, _obj, event) -> bool:  # noqa: N802 — Qt override
        if event.type() in (QEvent.Resize, QEvent.LayoutRequest):
            self.fit()
        return False

    def _room(self, widget: QWidget) -> int:
        """The page's width less the margins around ``widget``'s contents."""
        room = self._scroll.viewport().width()
        while widget is not None:
            margins = widget.contentsMargins()
            room -= margins.left() + margins.right()
            if widget.layout() is not None:
                margins = widget.layout().contentsMargins()
                room -= margins.left() + margins.right()
            if widget is self._page:
                break
            widget = widget.parentWidget()
        return room

    def fit(self) -> None:
        for index, (grids, rows) in enumerate(self._groups):
            room = min(self._room(grid.parentWidget()) for grid in grids)
            gap = max(0, max(grid.horizontalSpacing() for grid in grids))
            names = [min_width(row.name) for row in rows]
            fields = [_whole_width(row.field) for row in rows]
            measured = (room, gap, names, fields)
            if self._measured.get(index) == measured:
                continue             # our own changes come back as events
            self._measured[index] = measured
            # The widest row goes down first: often the rest then fits.
            order = sorted(range(len(rows)),
                           key=lambda i: names[i] + fields[i])
            while order and (max(names[i] for i in order) + gap
                             + max(fields[i] for i in order)) > room:
                order.pop()
            self._place(grids, rows, names, order)
            # What spans both columns can still widen the name column.
            while order and max(self._need(grid) for grid in grids) > room:
                order.pop()
                self._place(grids, rows, names, order)
        for panel in self._panels:
            panel.fit_width(self._room(panel.parentWidget()))

    @staticmethod
    def _need(grid: QGridLayout) -> int:
        margins = grid.contentsMargins()
        return grid.minimumSize().width() - margins.left() - margins.right()

    @staticmethod
    def _place(grids, rows, names, beside) -> None:
        for index, row in enumerate(rows):
            row.place(index not in beside)
        column = max((names[i] for i in beside), default=0)
        for grid in grids:
            grid.setColumnMinimumWidth(0, column)
