# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""A piece with a hinge (core.hinges) opening or closing on screen."""
from __future__ import annotations

import time

#: Seconds a door takes.
SWING = 0.45


class Swing:
    """One piece opening or closing on screen; the model changes at the end,
    in one undo step, so a frame of it costs nothing in a big model."""

    def __init__(self, vp, group, commit, parent=None, movers=None) -> None:
        """``parent`` (a world matrix) and ``movers`` (what the view draws
        for it) are for a piece inside another one."""
        from PySide6.QtCore import QTimer
        self.vp, self.group, self.commit = vp, group, commit
        self.parent = parent
        self.version = vp.scene.version
        self.t0 = time.perf_counter()
        self.over = False
        self.timer = QTimer(vp)
        self.timer.setInterval(16)
        self.timer.timeout.connect(self.tick)
        vp.begin_groups_preview([group] if movers is None else movers)
        self.timer.start()

    def tick(self) -> None:
        from core.hinges import swing_matrix
        if self.over:
            return
        if self.vp.scene.version != self.version:
            self.finish(False)               # the model changed meanwhile
            return
        t = min((time.perf_counter() - self.t0) / SWING, 1.0)
        if t >= 1.0:
            self.finish()
            return
        self.vp.set_groups_preview_matrix(
            swing_matrix(self.group, t * t * (3.0 - 2.0 * t), self.parent))

    def finish(self, commit: bool = True) -> None:
        if self.over:
            return
        self.over = True
        try:
            self.timer.stop()
            self.timer.deleteLater()
            self.vp.end_groups_preview()
            if commit and self.vp.scene.version == self.version:
                self.commit([self.group])
            self.vp.update()
        except RuntimeError:                 # the view is gone
            pass
