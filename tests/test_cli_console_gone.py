# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""The command line's messages never crash it: on Windows the console it
borrows can refuse writes («[Errno 22] Invalid argument»), and
``ingetrazo -i casa.igz -p`` then opened PyInstaller's crash box instead
of returning its exit code (Windows round 0.6.5)."""
from __future__ import annotations

import io

from views.headless import QuietStream


class _Broken(io.StringIO):
    def write(self, text):
        raise OSError(22, "Invalid argument")

    def flush(self):
        raise OSError(22, "Invalid argument")


def test_a_refused_write_is_dropped_not_raised():
    out = QuietStream(_Broken())
    print("ingetrazo: casa.igz has no sheets", file=out)
    out.flush()
    print("and the next one too", file=out)


def test_a_working_stream_gets_the_text():
    inner = io.StringIO()
    out = QuietStream(inner)
    print("Exported 3 sheets", file=out)
    out.flush()
    assert inner.getvalue() == "Exported 3 sheets\n"
