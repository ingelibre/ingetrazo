# SPDX-License-Identifier: GPL-3.0-or-later
"""Recorrido en grupo (examples/extensions/recorrido_grupo): several
engineers in one model over the local network. A room passes everybody's
walk round, keeps strangers out, and draws the others' engineers."""
import os
import sys
import time
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]
                       / "examples" / "extensions"))

from recorrido_grupo import find_walk, walk_state  # noqa: E402
from recorrido_grupo.figuras import COLORS, Crowd  # noqa: E402
from recorrido_grupo.red import (HEAD, MAGIC, Room, pack_state,  # noqa: E402
                                 parse_invitation, unpack_state)


def _pose(turn=0.0):
    from plugins.walkthrough.engineer import Engineer, idle_pose
    return Engineer().pose_frame(idle_pose(turn))


def _wait(rooms, until, seconds=3.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end:
        for r in rooms:
            r.poll()
        if until():
            return True
        time.sleep(0.01)
    return False


@pytest.fixture
def rooms():
    made = []

    def make(**kw):
        r = Room(bind="127.0.0.1", port=0, **kw)
        made.append(r)
        return r
    yield make
    for r in made:
        r.close()


def test_the_invitation_reads_back():
    assert parse_invitation("192.168.1.5:47650/k7p2qx") == (
        "192.168.1.5", 47650, "K7P2QX")
    assert parse_invitation(" 10.0.0.2 / ABCDEF ") == ("10.0.0.2", 47650,
                                                       "ABCDEF")
    for bad in ("", "192.168.1.5", "1.2.3.4:99999/ABCDEF", "1.2.3.4/ABC",
                "1.2.3.4/ABCDE0", ":5/ABCDEF"):
        assert parse_invitation(bad) is None


def test_a_state_packs_and_unpacks():
    rots, pos = _pose()
    body = pack_state(7, (1.0, 2.0, 3.0), 0.5, rots, pos)
    seq, feet, heading, r2, p2 = unpack_state(body)
    assert seq == 7 and np.allclose(feet, (1, 2, 3)) and heading == 0.5
    assert np.allclose(r2, rots, atol=1e-6) and np.allclose(p2, pos, atol=1e-6)
    assert unpack_state(body[:-1]) is None
    nan = bytearray(body)
    nan[-4:] = np.array([np.nan], "<f4").tobytes()
    assert unpack_state(bytes(nan)) is None


def test_three_people_see_each_other(rooms):
    host = rooms(host=True)
    a = rooms(host=False, code=host.code, address=("127.0.0.1", host.port))
    b = rooms(host=False, code=host.code, address=("127.0.0.1", host.port))
    rots, pos = _pose()
    for r, name in ((host, "Marco"), (a, "Ana"), (b, "Beto")):
        r.hello(name, COLORS[1])
    # A guest is known to the host after its first packet; say hello again
    # so the host, now knowing both, passes each one on.
    assert _wait([host, a, b], lambda: len(host.peers) == 2)
    for r, name in ((host, "Marco"), (a, "Ana"), (b, "Beto")):
        r.hello(name, COLORS[1])
    a.state(1, (1.0, 0.0, 0.0), 0.0, rots, pos)
    host.state(1, (5.0, 0.0, 0.0), 1.0, rots, pos)
    assert _wait([host, a, b], lambda: (
        {p.name for p in b.peers.values()} == {"Marco", "Ana"}
        and all(p.state is not None for p in b.peers.values())))
    seen = {p.name: p.state[1][0] for p in b.peers.values()}
    assert seen == {"Marco": 5.0, "Ana": 1.0}
    assert a.connected and b.connected
    # Ana stops walking, then leaves: Beto sees both.
    a.still()
    assert _wait([host, a, b], lambda: any(
        p.name == "Ana" and p.state is None for p in b.peers.values()))
    a.close()
    assert _wait([host, b], lambda: {p.name for p in b.peers.values()}
                 == {"Marco"})


def test_a_wrong_code_or_a_stranger_is_not_heard(rooms):
    host = rooms(host=True)
    wrong = rooms(host=False, code="ZZZZZZ" if host.code != "ZZZZZZ"
                  else "YYYYYY", address=("127.0.0.1", host.port))
    wrong.hello("Intruso", COLORS[0])
    _wait([host], lambda: False, seconds=0.3)
    assert host.peers == {}
    # Junk and a short packet are dropped too.
    host.sock.sendto(b"hola", ("127.0.0.1", host.port))
    junk = HEAD.pack(MAGIC, b"S", host.code.encode(), 5) + b"\x00" * 10
    wrong.sock.sendto(junk, ("127.0.0.1", host.port))
    _wait([host], lambda: False, seconds=0.3)
    assert all(p.state is None for p in host.peers.values())


def test_the_others_are_drawn_in_their_colour():
    from recorrido_grupo.red import Peer
    rots, pos = _pose()
    crowd = Crowd()
    assert crowd.mesh() is None
    p, q = Peer(1), Peer(2)
    p.name, p.color, p.state = "Ana", COLORS[1], (1, np.array([0.0, 0, 0]),
                                                  0.0, rots, pos)
    q.name, q.color, q.state = "Beto", COLORS[2], (1, np.array([3.0, 0, 0]),
                                                   0.0, rots, pos)
    crowd.follow([p, q])
    tris, colors, normals = crowd.mesh()
    n = crowd.figure.triangle_count
    assert tris.shape == (2 * n, 3, 3) == colors.shape == normals.shape
    # Both stand where they are, on the floor.
    assert abs(tris[:n, :, 0].mean()) < 0.5 and abs(
        tris[n:, :, 0].mean() - 3.0) < 0.5
    assert -0.05 < tris[:, :, 2].min() < 0.05
    # The vests differ, the rest of the figures do not.
    differ = np.any(np.abs(colors[:n] - colors[n:]) > 1e-3, axis=2)
    assert 500 < differ.sum() < 0.4 * n * 3
    assert [x[0] for x in crowd.labels()] == ["Ana", "Beto"]
    # Gone from the room, gone from the view.
    crowd.follow([q])
    assert len(crowd.mesh()[0]) == n


def test_a_figure_catches_up_smoothly():
    from recorrido_grupo.figuras import Figure
    rots, pos = _pose()
    f = Figure()
    f.aim((1, np.array([0.0, 0, 0]), 0.0, rots, pos))
    f.aim((2, np.array([1.0, 0, 0]), 0.0, rots, pos))
    f.step(1 / 60)
    assert 0.0 < f.position[0] < 0.5
    for _ in range(60):
        f.step(1 / 60)
    assert abs(f.position[0] - 1.0) < 1e-3


def test_the_walk_is_found_and_read():
    class Vp:
        _ext_mesh_overlays = []

    class Walk:
        playing = True
        figure = object()
        heading = 0.25
        draw_z = 1.5

        def __init__(self):
            self.pos = np.array([1.0, 2.0, 1.4])
            self._frame = _pose()

        def draw(self, viewport):
            return None

    vp = Vp()
    assert find_walk(vp) is None
    w = Walk()
    vp._ext_mesh_overlays = [Crowd().mesh, w.draw]
    assert find_walk(vp) is w
    feet, heading, rots, pos = walk_state(w)
    assert np.allclose(feet, (1.0, 2.0, 1.5)) and heading == 0.25
    w.playing = False
    assert find_walk(vp) is None


def test_the_session_sends_the_walk_and_draws_the_others(qapp=None):
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from recorrido_grupo import make_session

    class Vp:
        def __init__(self):
            self._ext_mesh_overlays = []
            self.updates = 0

        def update(self):
            self.updates += 1

    class App:
        def __init__(self):
            self.viewport = Vp()

    class Walk:
        playing = True
        figure = object()
        heading = 0.0

        def __init__(self, x):
            self.pos = np.array([x, 0.0, 0.0])
            self._frame = _pose()

        def draw(self, viewport):
            return None

    one, two = App(), App()
    s1, s2 = make_session(one), make_session(two)
    s1.name, s2.name = "Marco", "Ana"
    try:
        room = s1.open(bind="127.0.0.1", port=0)
        s2.join("127.0.0.1", room.port, room.code, bind="127.0.0.1")
        w1, w2 = Walk(0.0), Walk(4.0)
        one.viewport._ext_mesh_overlays.append(w1.draw)
        two.viewport._ext_mesh_overlays.append(w2.draw)
        end = time.monotonic() + 4.0
        while time.monotonic() < end and not (
                s1.crowd.figures and s2.crowd.figures):
            s1._hello = s2._hello = 0.0
            s1.tick()
            s2.tick()
            time.sleep(0.02)
        assert len(s1.crowd.figures) == 1 and len(s2.crowd.figures) == 1
        assert s1.crowd.mesh() is not None and two.viewport.updates > 0
        assert [x[0] for x in s2.crowd.labels()] == ["Marco"]
        # Ana stops walking: Marco's view loses her engineer.
        two.viewport._ext_mesh_overlays.clear()
        end = time.monotonic() + 3.0
        while time.monotonic() < end and s1.crowd.figures:
            s1.tick()
            s2.tick()
            time.sleep(0.02)
        assert not s1.crowd.figures
    finally:
        s1.leave()
        s2.leave()


def test_my_own_vest_takes_my_colour_and_is_put_back():
    from plugins.walkthrough.engineer import Engineer
    from recorrido_grupo.figuras import OwnVest
    figure = Engineer()
    before = figure.colors.copy()
    own = OwnVest()
    own.paint(figure, COLORS[1])
    changed = np.any(np.abs(figure.colors - before) > 1e-3, axis=2)
    assert 500 < changed.sum() < 0.4 * changed.size
    own.paint(figure, COLORS[2])
    assert np.any(np.abs(figure.colors - before) > 1e-3)
    own.restore()
    assert np.array_equal(figure.colors, before)


def test_he_steps_aside_when_someone_stands_where_he_starts():
    import math
    from recorrido_grupo import make_room

    class Walk:
        heading = math.pi / 2              # looking along +y: right is +x

        def __init__(self, wall_right=False):
            self.pos = np.array([0.0, 0.0, 0.0])
            self.wall_right = wall_right

        def _move(self, dx, dy, dist):
            if self.wall_right and dx > 0.5:
                return 0.0
            self.pos[:2] += np.array([dx, dy]) * dist
            return dist

    w = Walk()
    assert not make_room(w, 5, [(1, np.array([3.0, 0.0, 0.0]))])
    # The lowest id stays where he is.
    assert not make_room(w, 1, [(5, np.array([0.1, 0.0, 0.0]))])
    assert make_room(w, 5, [(1, np.array([0.1, 0.0, 0.0]))])
    assert abs(w.pos[0] - 1.0) < 1e-9
    # The third steps twice as far; with a wall on his right, to his left.
    w = Walk(wall_right=True)
    assert make_room(w, 9, [(1, np.zeros(3)), (5, np.zeros(3))])
    assert abs(w.pos[0] + 2.0) < 1e-9
    # The place is by the whole room, not by who is near: one who already
    # left the spot still counts, so two never take the same place.
    w = Walk()
    assert make_room(w, 9, [(5, np.zeros(3))], everybody=[1, 5])
    assert abs(w.pos[0] - 2.0) < 1e-9
    assert not make_room(object(), 9, [(1, np.zeros(3))])


def test_the_model_goes_only_to_who_has_the_code(tmp_path):
    import urllib.error
    import urllib.request
    from recorrido_grupo.red import ModelServer, fetch_model
    src = tmp_path / "copia.igz"
    src.write_bytes(b"PK\x03\x04 un modelo")
    server = ModelServer("ABCDEF", lambda: str(src), bind="127.0.0.1")
    try:
        got = fetch_model("127.0.0.1", server.port, "abcdef",
                          str(tmp_path / "recibido.igz"))
        assert Path(got).read_bytes() == src.read_bytes()
        for url in (f"http://127.0.0.1:{server.port}/modelo?c=ZZZZZZ",
                    f"http://127.0.0.1:{server.port}/modelo",
                    f"http://127.0.0.1:{server.port}/otra?c=ABCDEF"):
            with pytest.raises(urllib.error.HTTPError) as e:
                urllib.request.urlopen(url, timeout=5)
            assert e.value.code == 403
    finally:
        server.stop()
    # Not ready yet: «try later», not an empty model.
    server = ModelServer("ABCDEF", lambda: None, bind="127.0.0.1")
    try:
        with pytest.raises(OSError):
            fetch_model("127.0.0.1", server.port, "ABCDEF",
                        str(tmp_path / "nada.igz"))
        assert not (tmp_path / "nada.igz").exists()
    finally:
        server.stop()


def _two_sessions():
    from PySide6.QtWidgets import QApplication
    QApplication.instance() or QApplication([])
    from recorrido_grupo import make_session

    class Vp:
        def __init__(self):
            self._ext_mesh_overlays = []

        def update(self):
            pass

    class App:
        def __init__(self):
            self.viewport = Vp()
            self.scene = object()
            self.hooks = []

        def on_document_changed(self, fn):
            self.hooks.append(fn)

    host_app, guest_app = App(), App()
    host, guest = make_session(host_app), make_session(guest_app)
    host.name, guest.name = "Marco", "Ana"
    saved, opened = [], []

    def save_copy(path):
        Path(path).write_bytes(b"PK\x03\x04 version %d" % len(saved))
        saved.append(path)
    host.save_copy = save_copy

    def open_copy(path):
        opened.append(Path(path).read_bytes())
        guest_app.scene = object()       # a new tab in front
        return f"doc{len(opened)}"
    guest.open_copy = open_copy
    return host_app, guest_app, host, guest, saved, opened


def _until(sessions, done, seconds=5.0):
    end = time.monotonic() + seconds
    while time.monotonic() < end and not done():
        for s in sessions:
            s._hello = 0.0
            s.tick()
        time.sleep(0.02)
    return done()


def test_the_guest_gets_the_model_and_each_change_of_it():
    host_app, guest_app, host, guest, saved, opened = _two_sessions()
    try:
        room = host.open(bind="127.0.0.1", port=0)
        assert len(saved) == 1 and host.model_v == 1
        guest.join("127.0.0.1", room.port, room.code, bind="127.0.0.1")
        assert _until([host, guest], lambda: guest.got_v == 1)
        assert opened == [b"PK\x03\x04 version 0"]
        assert guest.scene is guest_app.scene and guest.here()
        # The host draws: a new copy a moment after he stops, then the
        # guest's tab is replaced by it.
        for fn in host_app.hooks:
            fn()
        assert _until([host, guest], lambda: guest.got_v == 2, 8.0)
        assert opened[-1] == b"PK\x03\x04 version 1" and len(saved) == 2
        assert guest.guest_doc == "doc2"
        # Another project in front of the host: its edits are not the room's.
        host_app.scene = object()
        for fn in host_app.hooks:
            fn()
        assert not host._dirty
    finally:
        host.leave()
        guest.leave()


def test_a_walking_guest_gets_the_change_when_the_walk_ends():
    host_app, guest_app, host, guest, saved, opened = _two_sessions()

    class Walk:
        playing = True
        figure = object()
        heading = 0.0
        _frame = None

        def __init__(self):
            self.pos = np.zeros(3)

        def draw(self, viewport):
            return None

    try:
        room = host.open(bind="127.0.0.1", port=0)
        guest.join("127.0.0.1", room.port, room.code, bind="127.0.0.1")
        assert _until([host, guest], lambda: guest.got_v == 1)
        walk = Walk()
        guest_app.viewport._ext_mesh_overlays.append(walk.draw)
        for fn in host_app.hooks:
            fn()
        assert _until([host, guest], lambda: guest.waiting_v == 2, 8.0)
        assert guest.got_v == 1 and len(opened) == 1
        guest_app.viewport._ext_mesh_overlays.clear()
        assert _until([host, guest], lambda: guest.got_v == 2)
        assert guest.waiting_v == 0
    finally:
        host.leave()
        guest.leave()


def test_everybody_sees_where_one_points():
    host_app, guest_app, host, guest, saved, opened = _two_sessions()
    try:
        room = host.open(bind="127.0.0.1", port=0)
        guest.join("127.0.0.1", room.port, room.code, bind="127.0.0.1")
        assert _until([host, guest], lambda: guest.got_v == 1)
        guest.point_at((1.0, 2.0, 3.0))
        assert _until([host, guest], lambda: [m[0] for m in host.marks()]
                      == ["Ana"])
        assert host.marks()[0][2] == (1.0, 2.0, 3.0)
        assert [m[0] for m in guest.marks()] == ["Ana"]     # her own too
        host.point_at((0.0, 0.0, 1.0))
        assert _until([host, guest], lambda: sorted(
            m[0] for m in guest.marks()) == ["Ana", "Marco"])
        guest.point_at(None)
        assert _until([host, guest], lambda: [m[0] for m in host.marks()]
                      == ["Marco"])
    finally:
        host.leave()
        guest.leave()


def test_a_copy_that_did_not_change_keeps_its_version():
    host_app, guest_app, host, guest, saved, opened = _two_sessions()

    def same(path):
        Path(path).write_bytes(b"PK\x03\x04 lo mismo")
        saved.append(path)
    host.save_copy = same
    try:
        host.open(bind="127.0.0.1", port=0)
        assert host.model_v == 1
        host._save_now()
        host._save_now()
        assert host.model_v == 1 and len(saved) == 3
        assert Path(host._copy).exists()
        assert len(list(Path(host._copy).parent.iterdir())) == 1
    finally:
        host.leave()
