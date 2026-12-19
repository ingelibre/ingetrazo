# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""One full QApplication for the whole test session, created BEFORE any test
module imports. Test files that need widgets (MainWindow, the tray) and
files that only need fonts used to create their own app at import time —
a QGuiApplication first meant every later widget test aborted, so the
outcome depended on which files were on the command line."""
import os
import sys

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

# The user's own extensions folder stays out of the suite, like their
# settings below. Every MainWindow a test built loaded whatever the developer
# had installed (core.extensions.user_plugins_dir): 09-10, with three
# extensions installed from the manager, tests/test_outliner.py went from
# 29 s to 174 s and the fast suite from 12 min to over an hour — and a
# result could depend on someone's extensions. Same for the app's local
# data (the manager's screenshot cache). Set before anything reads it.
import tempfile  # noqa: E402

_data_dir = tempfile.mkdtemp(prefix="ingetrazo-tests-data-")
os.environ["XDG_DATA_HOME"] = _data_dir
# The AI bridge's discovery records too: a test that starts a bridge wrote
# its record into the developer's real ai-bridges folder, and registering
# sweeps the dead records there — the folder a live IngeTrazo and its MCP
# client share. Tests that need their own folder still set it themselves.
os.environ["INGETRAZO_AI_REGISTRY"] = os.path.join(_data_dir, "ai-bridges")
# The pictures a .skp, .glb or .igz brings: Qt finds Windows' real folder
# whatever the environment says.
os.environ["INGETRAZO_TEXTURE_CACHE"] = os.path.join(
    _data_dir, "IngeTrazo", "textures")
if sys.platform == "win32":
    os.environ["APPDATA"] = _data_dir
    # core.paths.user_log_dir reads it: without this every test that rolls
    # a command back wrote its traceback into the developer's real
    # %LOCALAPPDATA%\IngeTrazo\ingetrazo-errors.log (ronda Windows 0.5.9).
    os.environ["LOCALAPPDATA"] = _data_dir
# «My Library» (core.user_library) reads the developer's own folders of
# components — Documents\IngeTrazo\Components by default. Every window the
# suite builds reads an empty one of its own instead.
os.environ["INGETRAZO_USER_LIBRARY"] = os.path.join(_data_dir, "my-library")

# Windows: the offscreen platform has NO font database there (fontconfig
# finds the fonts on Linux; on Windows nothing looks), so every glyph drew
# as an empty box — 3D text lost the O's counter and built faces for
# spaces, and every test that measures a label's width measured boxes.
# Pointed at the system fonts, and with the faces the app gets from the
# native platform (Segoe UI 9 pt; the "Sans" alias the tests and the
# Linux defaults name resolves to a sans-serif, not the alphabetically
# first family), the suite sees the text a Windows user sees.
_WIN_OFFSCREEN = (sys.platform == "win32"
                  and os.environ["QT_QPA_PLATFORM"] == "offscreen")
if _WIN_OFFSCREEN:
    os.environ.setdefault("QT_QPA_FONTDIR", os.path.join(
        os.environ.get("WINDIR", r"C:\Windows"), "Fonts"))

from PySide6.QtCore import Qt  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

if QApplication.instance() is None:
    # Every GL context sharing with the others, as main.py makes them
    # (_share_gl_contexts): the views draw one copy of each point cloud.
    QApplication.setAttribute(Qt.AA_ShareOpenGLContexts)
    QApplication(sys.argv[:1])

# The app's style goes on before any window exists, as main.py does through
# apply_theme. Left to the first test that applies a theme, setStyle walked
# every widget the earlier files had left behind and met one already gone:
# the SIGSEGV that took down a whole batch at test_theme_slate (12-11).
def _wear_app_style() -> None:
    from views import theme as _theme
    app = QApplication.instance()
    if not isinstance(app.style(), _theme.ChromeStyle):
        _theme._app_style = _theme.ChromeStyle("Fusion")
        app.setStyle(_theme._app_style)


_wear_app_style()

if _WIN_OFFSCREEN:
    from PySide6.QtGui import QFont  # noqa: E402
    for _alias in ("Sans", "Sans Serif", "DejaVu Sans"):
        QFont.insertSubstitutions(_alias, ["Segoe UI", "Arial"])
    QApplication.setFont(QFont("Segoe UI", 9))

# And a QSettings store of its own, thrown away with the session. The suite
# is not read-only about preferences: a test that exercises «new items
# inherit the last style» writes that style out, so it landed in the
# developer's real settings and POISONED ITS OWN NEXT RUN — the cota style
# test placed a cota with text_pos="below" and then failed the next day
# asserting "above". Isolating the store makes every run start from the
# same place, here and on the CI runner.
import tempfile  # noqa: E402

from PySide6.QtCore import QSettings  # noqa: E402

_settings_dir = tempfile.mkdtemp(prefix="ingetrazo-tests-settings-")
QSettings.setDefaultFormat(QSettings.IniFormat)
for scope in (QSettings.UserScope, QSettings.SystemScope):
    QSettings.setPath(QSettings.IniFormat, scope, _settings_dir)
# And for the whole IngeTrazos some tests start (main.py reads it): they
# wrote into the developer's own recent files (the 0.6.6 round on Windows).
os.environ["INGETRAZO_SETTINGS_DIR"] = _settings_dir

# The Components tray keeps the user's categories in a file of its own; the
# suite gets one that is thrown away with it, never the developer's real one.
os.environ.setdefault("INGETRAZO_CATEGORIES_DB",
                      os.path.join(_settings_dir, "component_categories.sqlite"))


import pytest  # noqa: E402


# The community extensions that ship inside IngeTrazo as packages
# (plugins/render_studio) stay out of the suite's windows, like the user's
# own extensions above: Render Studio's setup adds ~0.75 s to every
# MainWindow (1.3 s instead of 0.55 s, 05-12) and the suite builds
# thousands, and a third party's panels and toolbar would make every
# menu-, tab- and toolbar-counting test depend on them. Tests about them
# ask for them with the ``vendored_extensions`` fixture.
def _leave_vendored_out():
    from core import extensions
    from core.paths import app_root
    real = extensions._candidates
    shipped = (app_root() / "plugins").resolve()
    vendored = {p.name for p in extensions.vendored_plugin_dirs()}

    def candidates(p_dir):
        for found in real(p_dir):
            if found[0] in vendored and Path(p_dir).resolve() == shipped:
                continue
            yield found
    extensions._candidates = candidates
    return real


from pathlib import Path  # noqa: E402

_real_candidates = _leave_vendored_out()


@pytest.fixture
def vendored_extensions(monkeypatch):
    """The extensions shipped as packages (Render Studio) load again."""
    from core import extensions
    monkeypatch.setattr(extensions, "_candidates", _real_candidates)


@pytest.fixture(autouse=True)
def _world_drawing_axes():
    """The drawing axes are process-wide (core.axes, issue #44): a test that
    leaves a turned group open must not tilt the next one's inferences."""
    from core import axes
    axes.sync(None)
    yield
    axes.sync(None)


@pytest.fixture(autouse=True)
def _pipette_not_left_armed():
    """The toolbar's pipette is class-wide (``PaintTool.sample_armed``): a
    test that arms it and ends before the sampling click leaves every
    later Paint click in the same process sampling instead of painting —
    test_material_opacity_slider and test_paint_materials failed that way
    once a new test file moved them into such a CI batch (PR #1692)."""
    import sys as _sys
    paint = _sys.modules.get("tools.paint")
    if paint is not None:
        paint.PaintTool.sample_armed = False
    yield
    paint = _sys.modules.get("tools.paint")
    if paint is not None:
        paint.PaintTool.sample_armed = False


@pytest.fixture(autouse=True)
def _pool_tasks_finish_under_their_stubs(monkeypatch):
    """Work a test queued on Qt's global thread pool (the extension
    manager's catalog refresh) runs to its end BEFORE the test's
    monkeypatches are undone — ``monkeypatch`` is set up first, so it is
    torn down after this. Left running, such a task called the real
    ``refresh_catalog`` (network, 20 s timeout) and starved the pool for the
    next manager's refresh: «catalog refresh still pending» failures that
    moved from test to test (#1721)."""
    yield
    from PySide6.QtCore import QThreadPool
    QThreadPool.globalInstance().waitForDone(30000)


@pytest.fixture(autouse=True)
def _isolate_eyedropper():
    """Each test starts with normal paint clicks, even after an Alt tap."""
    from tools.paint import PaintTool

    PaintTool.sample_armed = False
    yield
    PaintTool.sample_armed = False


@pytest.fixture(autouse=True)
def _no_window_layout_left_behind():
    """Every test's main window opens with the factory layout. Closing one
    saves its layout and size (``ui/window_state``, ``ui/window_geometry``)
    into the suite's settings, and the next window of the run opened with
    them: on the offscreen platform that window's 3D view then never drew
    («QOpenGLWidget: No fbo, cannot render»), so a test that reads the
    view's buffers found nothing in them — test_mixed_drag_preview after
    test_material_popup, 05-12. A test that checks the layout is kept does
    so within itself."""
    yield
    from PySide6.QtCore import QSettings
    st = QSettings()
    st.remove("ui/window_state")
    st.remove("ui/window_geometry")


_exit_status = [0]


def pytest_sessionfinish(session, exitstatus):
    """Leave no Python-owned clipboard entry (``formats.clip.ClipMime``) in
    Qt's clipboard while the interpreter tears down — a Copy in a test puts
    one there, and the CI run of 9393ef5 passed and then segfaulted on exit."""
    _exit_status[0] = int(exitstatus)
    try:
        from PySide6.QtWidgets import QApplication
        if QApplication.instance() is not None:
            from formats import clip
            clip.flush()
            QApplication.clipboard().clear()
    except Exception:  # noqa: BLE001 - teardown must not fail the run
        pass


@pytest.hookimpl(trylast=True)
def pytest_unconfigure(config):
    """Leave without tearing the interpreter down. The windows the tests
    build outlive them (~170 MainWindows, see scripts/pytest_batches.py),
    and destroying them all at exit, in whatever order Python picks, is
    not something the app ever does: the public CI of 0.5.8 passed every
    test and then two batches segfaulted on exit («shared QObject was
    deleted directly»). Everything is reported by now; the status is
    pytest's own."""
    sys.stdout.flush()
    sys.stderr.flush()
    status = _exit_status[0]
    if sys.platform == "win32":
        # The Windows CRT exit still runs DLL detach handlers, where Qt can
        # crash even though all results have already been written.
        import ctypes
        from ctypes import wintypes

        kernel = ctypes.WinDLL("kernel32", use_last_error=True)
        kernel.GetCurrentProcess.restype = wintypes.HANDLE
        kernel.TerminateProcess.argtypes = (wintypes.HANDLE, wintypes.UINT)
        kernel.TerminateProcess.restype = wintypes.BOOL
        kernel.TerminateProcess(kernel.GetCurrentProcess(), status)
    os._exit(status)


@pytest.fixture(autouse=True, scope="session")
def _no_stray_autosave():
    """Every MainWindow a test builds armed the 5-minute auto-save timer,
    and the windows outlive their tests. Once the session ran past five
    minutes those timers fired inside later tests, and the tick's
    gc.collect() over half-torn-down Qt objects stalled or crashed the run
    (24-09: runs stuck at ~95 %, the faulthandler dump caught it in
    ``_on_autosave_tick``). The timer is still built and armed — the
    Preferences test reads its settings — then stopped at once; tests that
    exercise the tick call it directly."""
    from views.main_window import MainWindow
    original = MainWindow._setup_autosave

    def armed_but_stopped(self):
        original(self)
        self._autosave_timer.stop()

    MainWindow._setup_autosave = armed_but_stopped
    yield
    MainWindow._setup_autosave = original
