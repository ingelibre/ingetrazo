# SPDX-License-Identifier: GPL-3.0-or-later
"""En vivo (examples/extensions/en_vivo): live sharing over a local web
server. The secret links are the only way in; guests get only the blocks
they lack; a comment needs the comment link and lands in the document."""
import json
import os
import sys
import threading
import urllib.error
import urllib.request
from pathlib import Path

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtCore import QEventLoop, QSettings, QTimer  # noqa: E402
from PySide6.QtGui import QVector3D as V  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

sys.path.insert(0, str(Path(__file__).resolve().parents[1]
                       / "examples" / "extensions"))

from en_vivo.servidor import LiveServer  # noqa: E402

_qapp = QApplication.instance() or QApplication([])


def _get(url):
    try:
        with urllib.request.urlopen(url, timeout=5) as r:
            return r.status, r.read()
    except urllib.error.HTTPError as e:
        return e.code, b""


def _post(url, obj):
    req = urllib.request.Request(url, data=json.dumps(obj).encode(),
                                 headers={"Content-Type": "application/json"},
                                 method="POST")
    try:
        with urllib.request.urlopen(req, timeout=5) as r:
            return r.status
    except urllib.error.HTTPError as e:
        return e.code


@pytest.fixture
def server():
    got = []
    s = LiveServer("127.0.0.1", 0, on_comment=got.append)
    s.got = got
    s.start()
    yield s
    s.stop()


def test_only_the_secret_links_get_in(server):
    base = f"http://127.0.0.1:{server.port}"
    assert _get(base + "/")[0] == 404
    assert _get(base + "/?k=wrong")[0] == 404
    assert _get(base + "/api/state?k=" + "x" * 16)[0] == 404
    code, body = _get(base + "/?k=" + server.view_key)
    assert code == 200 and b"<canvas" in body
    links = server.links("127.0.0.1")
    assert server.view_key in links["view"]
    assert server.comment_key in links["comment"]
    assert server.view_key != server.comment_key


def test_state_blocks_and_roles(server):
    base = f"http://127.0.0.1:{server.port}"
    server.publish(order=["a1"], blocks={"a1": {"id": "a1", "n": 0,
                                                "pos": "", "rgb": ""}},
                   camera={"eye": [1, 2, 3], "target": [0, 0, 0], "fov": 45})
    st = json.loads(_get(base + "/api/state?k=" + server.view_key)[1])
    assert st["order"] == ["a1"] and st["camera"]["eye"] == [1, 2, 3]
    assert st["can_comment"] is False
    st = json.loads(_get(base + "/api/state?k=" + server.comment_key)[1])
    assert st["can_comment"] is True
    assert _get(base + "/api/block/a1?k=" + server.view_key)[0] == 200
    assert _get(base + "/api/block/zz?k=" + server.view_key)[0] == 404
    assert server.guest_count() == 1


def test_comments_need_the_comment_link_and_are_checked(server):
    base = f"http://127.0.0.1:{server.port}/api/comment?k="
    note = {"text": "Mover esta puerta", "point": [1, 2, 0], "name": "Ana"}
    assert _post(base + server.view_key, note) == 404
    assert server.got == []
    assert _post(base + server.comment_key, note) == 200
    assert server.got[0]["text"] == "Mover esta puerta"
    assert server.got[0]["point"] == [1.0, 2.0, 0.0]
    assert _post(base + server.comment_key, {"text": "  "}) == 400
    assert _post(base + server.comment_key,
                 {"text": "x", "point": ["a", 1, 2]}) == 400
    big = {"text": "x" * 5000}
    assert _post(base + server.comment_key, big) == 413
    _post(base + server.comment_key, {"text": "y" * 900})
    assert len(server.got[-1]["text"]) == 500


def test_events_tell_guests_of_each_change(server):
    url = (f"http://127.0.0.1:{server.port}/api/events?k="
           + server.view_key)
    lines = []

    def read():
        with urllib.request.urlopen(url, timeout=5) as r:
            for raw in r:
                if raw.startswith(b"data:"):
                    lines.append(int(raw.split(b":")[1]))
                    if len(lines) >= 2:
                        return
    th = threading.Thread(target=read, daemon=True)
    th.start()
    loop = QEventLoop()
    QTimer.singleShot(300, loop.quit)
    loop.exec()
    server.publish(camera={"eye": [0, 0, 1], "target": [0, 0, 0]})
    th.join(5)
    assert len(lines) == 2 and lines[1] > lines[0]


def test_blocks_are_cached_per_object():
    from core.group import Group
    from core.mesh import Mesh
    from core.scene import Scene
    from en_vivo.escena import SceneBlocks
    s = Scene()
    for x in (0, 3):
        m = Mesh()
        m.add_face([V(x, 0, 0), V(x + 1, 0, 0), V(x + 1, 1, 0), V(x, 1, 0)])
        s.groups.append(Group(mesh=m))
    sb = SceneBlocks()
    first = sb.update(s)
    assert len(first) == 3 and sb.blocks[first[1]]["n"] == 2
    again = sb.update(s)
    assert again == first
    s.groups[1].mesh.add_face([V(3, 0, 1), V(4, 0, 1), V(4, 1, 1)])
    third = sb.update(s)
    assert third[1] == first[1] and third[2] != first[2]
    assert sb.blocks[third[2]]["n"] == 3
    del s.groups[0]
    fourth = sb.update(s)
    assert first[1] not in sb.blocks and len(fourth) == 2


def test_a_paint_and_its_undo_reach_the_guests(tmp_path):
    """Painting changes no geometry: the guest kept the picture a face had
    before (Marco, 18-12, the Plaza's paving shown as water)."""
    from core.group import Group
    from core.history import History, SetFaceColorCommand, SetFaceTextureCommand
    from core.mesh import Mesh
    from core.scene import Scene
    from en_vivo.escena import SceneBlocks
    s = Scene()
    m = Mesh()
    face = m.add_face([V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0)])
    s.groups.append(Group(mesh=m))
    sb = SceneBlocks()
    plain = sb.update(s)[1]
    h = History(s)
    h.execute(SetFaceTextureCommand([face], {"path": _png(tmp_path / "a.png"),
                                             "sw": 1.0, "sh": 1.0}))
    painted = sb.update(s)[1]
    assert painted != plain and sb.blocks[painted].get("tex")
    h.undo()
    assert sb.update(s)[1] == plain
    h.execute(SetFaceColorCommand([face], (0.1, 0.2, 0.9)))
    assert sb.update(s)[1] not in (plain, painted)


def _png(path, w=4, h=2):
    from PySide6.QtGui import QColor, QImage
    img = QImage(w, h, QImage.Format_ARGB32)
    img.fill(QColor(200, 30, 30))
    img.save(str(path))
    return str(path)


def test_pictures_figures_and_images_reach_the_guests(tmp_path):
    """Marco, 13-12: the phone showed a car's wheels and the engineer
    figure as flat colour. A textured face sends its picture and UVs, a
    face-me figure its foot and facing (the guest turns it) with the
    picture spanning it, a reference image a textured quad — and the
    server hands out those pictures, and no other file."""
    import base64
    import numpy as np
    from core.group import Group
    from core.image_plane import ImagePlane
    from core.mesh import Mesh
    from core.scene import Scene
    from en_vivo.escena import SceneBlocks, TEXTURES
    pic = _png(tmp_path / "rueda.png")
    s = Scene()
    m = Mesh()
    f = m.add_face([V(0, 0, 0), V(2, 0, 0), V(2, 1, 0), V(0, 1, 0)])
    f.attrs["texture"] = {"path": pic, "sw": 2.0, "sh": 1.0}
    s.groups.append(Group(mesh=m))
    fm = Mesh()
    ff = fm.add_face([V(5, 0, 0), V(5.7, 0, 0), V(5.7, 0, 1.7), V(5, 0, 1.7)])
    ff.attrs["texture"] = {"path": pic, "sw": 0.7, "sh": 1.7}
    fig = Group(mesh=fm)
    fig.billboard = True
    s.groups.append(fig)
    s.image_planes.append(ImagePlane(pic, V(0, 5, 0), V(2, 0, 0), V(0, 1, 0)))
    sb = SceneBlocks()
    order = sb.update(s)
    blocks = [sb.blocks[b] for b in order]
    worn = [b for b in blocks if b.get("tex")]
    assert len(worn) == 3                       # face, figure, image
    tid = worn[0]["tex"][0]
    assert TEXTURES[tid] == pic
    figure = next(b for b in blocks if "bb" in b)
    assert figure["bb"][:3] == pytest.approx([5.35, 0.0, 0.0], abs=1e-4)
    assert figure["lines"] == ""                 # no rectangle round it
    uv = np.frombuffer(base64.b64decode(figure["uv"]), dtype=np.float32)
    assert uv.min() == pytest.approx(0.0) and uv.max() == pytest.approx(1.0)
    srv = LiveServer(host="127.0.0.1")
    srv.start()
    try:
        srv.publish(order=order, blocks=sb.blocks, textures={tid: pic})
        base = f"http://127.0.0.1:{srv.port}"
        k = srv.view_key
        with urllib.request.urlopen(f"{base}/api/tex/{tid}?k={k}") as r:
            assert r.headers["Content-Type"] == "image/png"
            assert r.read() == Path(pic).read_bytes()
        for bad in (f"/api/tex/{tid}?k=wrong", "/api/tex/nothere?k=" + k,
                    "/api/tex/..%2F..%2Fetc%2Fpasswd?k=" + k):
            with pytest.raises(urllib.error.HTTPError):
                urllib.request.urlopen(base + bad)
    finally:
        srv.stop()


@pytest.fixture
def win(tmp_path, monkeypatch):
    # The settings stay in the suite's own folder (conftest): pointing
    # QSettings elsewhere here outlived the test and broke later files.
    import core.extensions as extensions
    monkeypatch.setattr(extensions, "user_plugins_dir",
                        lambda: tmp_path / "plugins")
    from views.main_window import MainWindow
    w = MainWindow()
    w.resize(1000, 700)
    w.show()
    _qapp.processEvents()
    yield w
    w._saved_version = w.viewport.scene.version
    w.close()


def test_the_session_publishes_edits_and_takes_comments(win):
    from views.extension_api import ExtensionApp
    import en_vivo
    app = ExtensionApp(win, "en_vivo")
    session = en_vivo.make_session(app)
    server = session.start(host="127.0.0.1")
    try:
        base = f"http://127.0.0.1:{server.port}"
        st = json.loads(_get(base + "/api/state?k=" + server.view_key)[1])
        n0 = len(st["order"])
        assert st["camera"] is not None
        scene = win.viewport.scene
        scene.mesh.add_face([V(0, 0, 0), V(2, 0, 0), V(2, 2, 0), V(0, 2, 0)])
        scene.version += 1
        win.viewport.notify_scene_changed()
        session._dirty = True
        session.tick()
        st2 = json.loads(_get(base + "/api/state?k=" + server.view_key)[1])
        assert st2["rev"] > st["rev"] and st2["order"] != st["order"]
        assert len(st2["order"]) == n0
        undo_before = len(win.viewport.history.undo_stack)
        assert _post(base + "/api/comment?k=" + server.comment_key,
                     {"text": "Más alto", "point": [1, 1, 0]}) == 200
        loop = QEventLoop()
        QTimer.singleShot(100, loop.quit)
        loop.exec()
        assert [c["text"] for c in session.comments()] == ["Más alto"]
        assert len(win.viewport.history.undo_stack) == undo_before + 1
        session.tick()
        st3 = json.loads(_get(base + "/api/state?k=" + server.view_key)[1])
        assert st3["comments"][0]["text"] == "Más alto"
    finally:
        session.stop()
    assert not session.running
    with pytest.raises(OSError):
        urllib.request.urlopen(f"http://127.0.0.1:{server.port}/", timeout=2)


def test_a_chat_with_one_link(win):
    """One link to share (Marco, 18-12), and a chat: a guest writes with no
    point, the author answers from the panel, and both reach every guest;
    a guest cannot pass for the author."""
    from views.extension_api import ExtensionApp
    import en_vivo
    app = ExtensionApp(win, "en_vivo")
    session = en_vivo.make_session(app)
    server = session.start(host="127.0.0.1")
    try:
        base = f"http://127.0.0.1:{server.port}"
        talk = base + "/api/comment?k=" + server.comment_key
        assert _post(talk, {"text": "¿Y la rampa?", "name": "Ana",
                            "point": None, "author": True}) == 200
        loop = QEventLoop()
        QTimer.singleShot(100, loop.quit)
        loop.exec()
        session.say("  Va al lado este  ", "Autor")
        session.say("   ", "Autor")                      # nothing to send
        session.tick()
        st = json.loads(_get(base + "/api/state?k=" + server.comment_key)[1])
        said = [(c["name"], c["text"], bool(c.get("author")), c["point"])
                for c in st["comments"]]
        assert said == [("Ana", "¿Y la rampa?", False, None),
                        ("Autor", "Va al lado este", True, None)]
        assert st["can_comment"]
    finally:
        session.stop()


def test_the_author_sees_the_guests_pins(win):
    """A comment on a point shows in the author's view too, as a red pin,
    only while sharing."""
    from PySide6.QtGui import QImage, QPainter
    from views.extension_api import ExtensionApp
    import en_vivo
    app = ExtensionApp(win, "en_vivo")
    session = en_vivo.make_session(app)

    def red(img):
        return sum(1 for y in range(0, img.height(), 2)
                   for x in range(0, img.width(), 2)
                   if img.pixelColor(x, y).red() > 200
                   and img.pixelColor(x, y).green() < 80)

    def paint():
        img = QImage(win.viewport.width(), win.viewport.height(),
                     QImage.Format_ARGB32)
        img.fill(0)
        p = QPainter(img)
        en_vivo.draw_pins(app, session, win.viewport, p)
        p.end()
        return img
    session._take_comment({"text": "Aquí", "name": "Ana",
                           "point": [0.0, 0.0, 0.0], "time": 0})
    assert red(paint()) == 0                       # not sharing: nothing
    session.start(host="127.0.0.1")
    try:
        app.place_camera((5, -5, 4), (0, 0, 0))
        assert red(paint()) > 10
    finally:
        session.stop()


def test_the_panel_shows_one_link_and_answers(win):
    from PySide6.QtWidgets import QLineEdit
    from views.extension_api import ExtensionApp
    import en_vivo
    app = ExtensionApp(win, "en_vivo")
    session = en_vivo.make_session(app)
    t = en_vivo.texts()
    w = en_vivo._panel(app, session, t)
    try:
        session.start(host="127.0.0.1")
        links = [e.text() for e in w.findChildren(QLineEdit)
                 if e.isReadOnly()]
        assert links == [session.server.links()["comment"]]
        w._say.setText("Hola")
        w._say.returnPressed.emit()
        assert [c["text"] for c in session.comments()] == ["Hola"]
        assert w._say.text() == ""
    finally:
        session.stop()
        w.deleteLater()


def test_setup_adds_the_panel(win):
    from views.extension_api import ExtensionApp
    import en_vivo
    app = ExtensionApp(win, "en_vivo")
    en_vivo.setup(app)
    assert "extension_en_vivo" in win.extension_panels()
    app._en_vivo.stop()


def test_the_guests_get_the_edges_colours_and_style(win):
    """The phone sees what the laptop shows (Marco, 13-12): the edges the
    viewport draws (not the soft ones), each face's front and back colour,
    unpainted faces in the style's colours, and the style's background."""
    import base64
    import numpy as np
    from core.orient import orient_outward
    from views.extension_api import ExtensionApp
    import en_vivo
    scene = win.viewport.scene
    p = [V(0, 0, 0), V(1, 0, 0), V(1, 1, 0), V(0, 1, 0)]
    q = [V(x.x(), x.y(), 1) for x in p]
    faces = [scene.mesh.add_face(p), scene.mesh.add_face(q)]
    for i in range(4):
        j = (i + 1) % 4
        faces.append(scene.mesh.add_face([p[i], p[j], q[j], q[i]]))
    orient_outward(scene.mesh)
    faces[1].attrs["color"] = (1.0, 0.0, 0.0)          # a red top
    soft = next(e for e in scene.mesh.edges
                if e.v0.position.z() != e.v1.position.z())
    soft.soft = True                                   # one vertical soft
    scene.version += 1
    app = ExtensionApp(win, "en_vivo")
    session = en_vivo.make_session(app)
    server = session.start(host="127.0.0.1")
    try:
        session._dirty = True
        session.tick()
        base = f"http://127.0.0.1:{server.port}"
        st = json.loads(_get(base + "/api/state?k=" + server.view_key)[1])
        style = win.viewport._view_style()
        assert st["look"]["bg"] == list(style.background)[:3]
        assert st["look"]["edge"] == list(style.edge_color)[:3]
        blocks = [json.loads(_get(f"{base}/api/block/{b}?k="
                                  + server.view_key)[1]) for b in st["order"]]
        lines = np.concatenate([np.frombuffer(base64.b64decode(b["lines"]),
                                              np.float32) for b in blocks])
        assert len(lines) // 6 == 11                   # 12 edges, 1 soft
        rgb = np.concatenate([np.frombuffer(base64.b64decode(b["rgb"]),
                                            np.uint8) for b in blocks])
        pairs = {tuple(rgb[i:i + 6]) for i in range(0, len(rgb), 6)}
        from core.style import DEFAULT_FACE_COLOR
        front = tuple(int(round(d * c * 255)) for d, c in
                      zip(DEFAULT_FACE_COLOR, style.front_color))
        assert (255, 0, 0, 255, 0, 0) in pairs         # painted: both sides
        from core.style import effective_back_color
        back = tuple(int(round(c * 255))
                     for c in effective_back_color(style, scene))
        assert front + back in pairs                   # unpainted sides
    finally:
        session.stop()
