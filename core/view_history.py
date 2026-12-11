# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Camera ▸ Previous View / Next View: the views the camera rested on.

A user asked for «vista previa» / «zoom previous» (12-2026): back to where
the camera was before the last orbit, pan, zoom, standard view or scene,
as a CAD program's Zoom Previous. The window records the camera each time
it comes to rest; this is the list. Going back and then moving the camera
drops the views ahead, as a browser's history does.

Plain values only (no Qt): an entry is whatever the caller gives — the
window gives ``(Pose, lens dict)`` — and ``same`` tells two apart."""
from __future__ import annotations

#: Views kept per viewport; the oldest go first.
LIMIT = 50


class ViewHistory:
    def __init__(self, same, limit: int = LIMIT) -> None:
        #: ``same(a, b)``: True when two entries are the same view.
        self._same = same
        self._limit = max(2, int(limit))
        self._views: list = []
        self._at = -1

    def __len__(self) -> int:
        return len(self._views)

    def current(self):
        return self._views[self._at] if self._at >= 0 else None

    def record(self, view) -> bool:
        """The camera came to rest on ``view``. Returns False when that is
        the view already current (nothing recorded)."""
        here = self.current()
        if here is not None and self._same(here, view):
            return False
        del self._views[self._at + 1:]          # a new branch: drop ahead
        self._views.append(view)
        if len(self._views) > self._limit:
            del self._views[:len(self._views) - self._limit]
        self._at = len(self._views) - 1
        return True

    def can_go_back(self) -> bool:
        return self._at > 0

    def can_go_forward(self) -> bool:
        return 0 <= self._at < len(self._views) - 1

    def back(self, live=None):
        """The view before the current one, or None. ``live``: where the
        camera is now — when it moved since the last record (it is still
        moving, or came to rest a moment ago), that is the view to come
        back FROM, so it is recorded first."""
        if live is not None:
            self.record(live)
        if not self.can_go_back():
            return None
        self._at -= 1
        return self._views[self._at]

    def forward(self):
        """The view after the current one (after going back), or None."""
        if not self.can_go_forward():
            return None
        self._at += 1
        return self._views[self._at]
