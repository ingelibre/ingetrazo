# SPDX-License-Identifier: GPL-3.0-or-later
"""The extension's interactive session (#1880): frames, keys before the
window's shortcuts, Esc always ends, a broken handler frees the view; and
the public rays: pixel_to_ray, ray_plane, cast_ray, place_camera."""
import math
import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import (QEvent, QEventLoop, QPointF, QSettings, Qt,  # noqa: E402
                            QTimer)
from PySide6.QtGui import QKeyEvent, QMouseEvent, QVector3D  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from views.interactive_session import MAX_DT  # noqa: E402

_qapp = QApplication.instance() or QApplication([])


def _wait(ms):
    loop = QEventLoop()
    QTimer.singleShot(ms, loop.quit)
    loop.exec()


class _Rec:
    def __init__(self):
        self.frames, self.keys, self.mouse, self.ends = [], [], [], []

    def on_frame(self, dt):
        self.frames.append(dt)

    def on_key(self, key, pressed, mods, text):
        self.keys.append((key, pressed))

    def on_mouse(self, kind, x, y, button, mods):
        self.mouse.append(kind)
        return True

    def on_end(self, reason):
        self.ends.append(reason)


@pytest.fixture
def win(tmp_path, monkeypatch):
    import sys
    store = tmp_path / "settings"
    store.mkdir()
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, str(store))
    shared = next(m._settings_dir for n, m in list(sys.modules.items())
                  if n.endswith("conftest") and hasattr(m, "_settings_dir"))
    import core.extensions as extensions
    monkeypatch.setattr(extensions, "user_plugins_dir",
                        lambda: tmp_path / "plugins")
    from views.main_window import MainWindow
    w = MainWindow()
    w.resize(900, 700)
    w.show()
    _qapp.processEvents()
    yield w
    s = getattr(w.viewport, "_interactive_session", None)
    if s is not None:
        s.end("closed")
    w._saved_version = w.viewport.scene.version
    w.close()
    QSettings.setPath(QSettings.IniFormat, QSettings.UserScope, shared)


def _app(w):
    from views.extension_api import ExtensionApp
    return ExtensionApp(w, "test.session")


def _key(vp, kind, key):
    ev = QKeyEvent(kind, key, Qt.NoModifier)
    QApplication.sendEvent(vp, ev)
    return ev


def test_frames_keys_and_escape(win):
    app, rec = _app(win), _Rec()
    s = app.start_session(rec)
    assert app.session() is s
    s.step(0.5)
    assert rec.frames == [MAX_DT]           # dt clamped
    for _ in range(40):
        if len(rec.frames) >= 3:
            break
        _wait(25)
    assert len(rec.frames) >= 3
    _key(win.viewport, QEvent.KeyPress, Qt.Key_W)
    _key(win.viewport, QEvent.KeyRelease, Qt.Key_W)
    assert rec.keys == [(Qt.Key_W, True), (Qt.Key_W, False)]
    # The window's shortcuts do not take the key while the session is open.
    ov = QKeyEvent(QEvent.ShortcutOverride, Qt.Key_L, Qt.NoModifier)
    QApplication.sendEvent(win.viewport, ov)
    assert ov.isAccepted()
    _key(win.viewport, QEvent.KeyPress, Qt.Key_Escape)
    assert rec.ends == ["escape"] and not s.active
    assert app.session() is None
    n = len(rec.frames)
    _wait(80)
    assert len(rec.frames) == n             # no frames after the end


def test_mouse_consumed_and_new_session_replaces(win):
    app, rec = _app(win), _Rec()
    app.start_session(rec)
    vp = win.viewport
    ev = QMouseEvent(QEvent.MouseButtonPress, QPointF(10, 10), QPointF(10, 10),
                     Qt.LeftButton, Qt.LeftButton, Qt.NoModifier)
    QApplication.sendEvent(vp, ev)
    assert rec.mouse == ["press"]
    rec2 = _Rec()
    app.start_session(rec2)
    assert rec.ends == ["replaced"]
    assert app.session() is not None and app.session().handler is rec2


def test_broken_handler_ends_session(win):
    class Bad(_Rec):
        def on_frame(self, dt):
            raise ValueError("boom")
    app, bad = _app(win), Bad()
    s = app.start_session(bad)
    s.step(0.01)
    assert not s.active and bad.ends == ["error"]
    assert win.viewport.hasMouseTracking() == s._had_tracking


def test_capture_mouse_hides_and_restores_cursor(win):
    app = _app(win)
    s = app.start_session(_Rec(), capture_mouse=True)
    assert win.viewport.cursor().shape() == Qt.BlankCursor
    s.end()
    assert win.viewport.cursor().shape() != Qt.BlankCursor


@pytest.mark.parametrize("obeys", [True, False])
def test_a_held_pointer_turns_by_what_the_hand_moved(win, monkeypatch, obeys):
    """The moves already on their way when the pointer is put back in the
    middle are told from its old place; and a desktop may not let it be
    moved. Each counted from the middle: 60 px of hand were hundreds."""
    from PySide6.QtCore import QEvent, QPointF, Qt
    from PySide6.QtGui import QMouseEvent
    vp = win.viewport
    looks = []

    class Look(_Rec):
        def on_look(self, dx, dy):
            looks.append((dx, dy))
    s = _app(win).start_session(Look(), capture_mouse=True)
    puts = []

    def put_back():
        puts.append(1)
        s._warping = obeys
    monkeypatch.setattr(s, "_centre_pointer", put_back)
    s._warping = obeys
    cx, cy = s._centre().x(), s._centre().y()

    def move(x, y):
        e = QMouseEvent(QEvent.MouseMove, QPointF(x, y), QPointF(x, y),
                        Qt.NoButton, Qt.NoButton, Qt.NoModifier)
        s.eventFilter(vp, e)
    # From the menu where the game was chosen: that is no move of the hand.
    move(20, 5)
    assert not looks
    if obeys:
        move(cx, cy)
        assert sum(abs(a) + abs(b) for a, b in looks) == 0
    x = cx if obeys else 20
    y = cy if obeys else 5
    far = vp.width() // 4 + 10
    for _ in range(far // 5):
        x += 5
        move(x, y)
    assert sum(a for a, _b in looks) == far // 5 * 5
    if obeys:
        assert puts
        looks.clear()
        move(x + 5, y)              # still on its way from the old place
        move(cx + 5, cy)            # and the first one from the middle
        assert looks == [(5, 0), (5, 0)]
    s.eventFilter(vp, QEvent(QEvent.Leave))
    looks.clear()
    move(3, 3)                      # comes back somewhere else
    assert not looks
    s.end()


def test_public_rays(win):
    app = _app(win)
    vp = win.viewport
    app.place_camera((0, -10, 3), (0, 0, 0))
    ray = app.pixel_to_ray(vp.width() / 2, vp.height() / 2)
    assert ray is not None
    o, d = ray
    assert abs(math.hypot(*d) - 1) < 1e-5
    assert d[1] > 0.9                       # looks along +Y toward target
    hit = app.ray_plane((0, 0, 5), (0, 0, -1), (0, 0, 0), (0, 0, 1))
    assert hit == pytest.approx((0, 0, 0), abs=1e-6)
    assert app.ray_plane((0, 0, 5), (0, 0, 1), (0, 0, 0), (0, 0, 1)) is None
    # A box on the ground: the ray from above meets its top at z = 1.
    m = win.viewport.scene.mesh
    p = [QVector3D(x, y, z) for z in (0, 1) for x, y in
         ((-1, -1), (1, -1), (1, 1), (-1, 1))]
    for f in ((0, 1, 5, 4), (1, 2, 6, 5), (2, 3, 7, 6), (3, 0, 4, 7),
              (4, 5, 6, 7), (3, 2, 1, 0)):
        m.add_face([p[i] for i in f])
    win.viewport.update()
    t = app.cast_ray((0, 0, 5), (0, 0, -3))
    assert t == pytest.approx(4.0, abs=1e-4)
    assert app.cast_ray((0, 0, 5), (0, 0, 1)) is None
    assert app.cast_ray((0, 0, 5), (0, 0, -1), reach=2.0) is None
    assert app.place_camera((1, 1, 1), (1, 1, 1)) is False


def test_an_ended_session_lets_go_of_its_handler(win):
    import gc
    import weakref

    class Game:
        pass
    app = _app(win)
    game = Game()
    gone = weakref.ref(game)
    session = app.start_session(game)
    session.end()
    del game
    gc.collect()
    assert gone() is None
    assert not session.gamepad(None, 0.1) and not session.active


def test_a_key_released_elsewhere_is_let_go(win):
    """The desktop's own shortcut (a screen recording: Ctrl+Shift+Alt+R)
    takes the release of Shift: the next key without it says it is up. And
    what is held when the view loses the keyboard is let go."""
    from PySide6.QtGui import QFocusEvent

    class Keys:
        def __init__(self):
            self.said = []

        def on_key(self, key, pressed, mods, text):
            self.said.append((key, pressed))

    def send(key, mods, kind=QEvent.KeyPress, repeat=False):
        QApplication.sendEvent(win.viewport,
                               QKeyEvent(kind, key, mods, "", repeat))

    from views.interactive_session import start_session
    game = Keys()
    session = start_session(win.viewport, game)
    try:
        send(Qt.Key_Shift, Qt.ShiftModifier)
        send(Qt.Key_W, Qt.ShiftModifier)                # running: still held
        assert game.said == [(Qt.Key_Shift, True), (Qt.Key_W, True)]
        send(Qt.Key_W, Qt.NoModifier, repeat=True)      # Shift went up unseen
        assert game.said[2:] == [(Qt.Key_Shift, False)]
        QApplication.sendEvent(win.viewport, QFocusEvent(QEvent.FocusOut))
        assert game.said[3:] == [(Qt.Key_W, False)]
        send(Qt.Key_W, Qt.NoModifier, QEvent.KeyRelease)
        assert session.active
    finally:
        session.end()
