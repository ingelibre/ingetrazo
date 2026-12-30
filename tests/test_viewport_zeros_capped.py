# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The zeros the static buffers reuse stay under a size, not only a count.

``views.viewport._support._zeros`` keeps one blob of zeros per size, so an
upload passes a gone object's place over by identity. The room after the
opaque batch is one of them, 0.75 to 25 MB, and its size changes with
every edit that changes how many faces there are: capped at 257 entries
only, the memory check of 0.6.5 watched it grow ~1.5 MB per
draw-push-group-undo of a box, close to 100 MB after a few dozen."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")


def test_the_zeros_kept_stay_under_their_cap():
    from views.viewport import _support as S
    S._ZEROS.clear()
    try:
        for i in range(300):                    # a room of ~1 MB per edit
            S._zeros((1 << 20) + 24 * i)
        assert sum(S._ZEROS) <= S._ZEROS_MAX_BYTES
        n = (1 << 20) + 24 * 299
        assert S._zeros(n) is S._zeros(n)       # one object per size still
        assert S._zeros(n) == bytes(n)
        big = S._ZEROS_MAX_BYTES + 24
        z = S._zeros(big)
        assert len(z) == big and not any(z[:64]) and big not in S._ZEROS
        assert sum(S._ZEROS) <= S._ZEROS_MAX_BYTES
    finally:
        S._ZEROS.clear()
