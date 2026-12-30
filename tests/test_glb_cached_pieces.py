# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""``cached_pieces``: a big model is exported again in a few seconds because the
meshes that did not change are written from their kept bytes. The file must be
the same one the plain export writes, after every kind of change."""
from __future__ import annotations

import os

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import pytest  # noqa: E402
from PySide6.QtGui import QMatrix4x4, QVector3D as V  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

if QApplication.instance() is None:
    QApplication([])

from core.group import Group  # noqa: E402
from core.mesh import Mesh  # noqa: E402
from core.scene import Scene  # noqa: E402
from formats import gltf  # noqa: E402


def _box(x0, color=(0.8, 0.2, 0.2)):
    m = Mesh()
    f = m.add_face([V(x0, 0, 0), V(x0 + 1, 0, 0), V(x0 + 1, 1, 0), V(x0, 1, 0)])
    f.attrs["color"] = list(color)
    return m


def _scene():
    s = Scene()
    proto = _box(0.0)
    for i, dx in enumerate((3.0, 6.0)):
        g = Group(proto, "silla")
        xf = QMatrix4x4()
        xf.translate(dx, 0, 0)
        g.xform = xf
        s.groups.append(g)
    s.groups.append(Group(_box(10.0, (0.1, 0.9, 0.1)), "otro"))
    s.loose_mesh.add_face([V(0, 5, 0), V(1, 5, 0), V(1, 6, 0), V(0, 6, 0)])
    return s


def _write(scene, path, cached):
    if cached:
        with gltf.cached_pieces():
            gltf.save_glb(scene, path)
    else:
        gltf.save_glb(scene, path)
    return path.read_bytes()


@pytest.fixture(autouse=True)
def _clean():
    gltf.forget_pieces()
    yield
    gltf.forget_pieces()


def test_cached_export_is_the_plain_export_and_reuses_the_meshes(tmp_path):
    s = _scene()
    plain = _write(s, tmp_path / "a.glb", False)
    assert _write(s, tmp_path / "b.glb", True) == plain          # cold
    assert gltf._piece_store                                      # kept
    kept = dict(gltf._piece_store)
    assert _write(s, tmp_path / "c.glb", True) == plain          # warm
    assert all(gltf._piece_store[k] is v for k, v in kept.items())   # the same entries, not worked out again


@pytest.mark.parametrize("change", ["move", "paint", "soft", "hide_face", "group_paint"])
def test_a_change_shows_in_the_cached_export(tmp_path, change):
    s = _scene()
    _write(s, tmp_path / "w.glb", True)                           # warm cache
    g = s.groups[2]
    face = g.mesh.faces[0]
    if change == "move":
        v = face.loop[0]
        v.position = v.position + V(0.0, 0.0, 0.5)
    elif change == "paint":
        face.attrs["color"] = [0.0, 0.0, 1.0]
    elif change == "soft":
        for e in g.mesh.edges:
            e.soft = True
    elif change == "hide_face":
        face.attrs["hidden"] = True
    elif change == "group_paint":
        g.material = {"color": (0.5, 0.5, 0.0), "opacity": 1.0}
    plain = _write(s, tmp_path / "p.glb", False)
    assert _write(s, tmp_path / "c.glb", True) == plain


def test_the_cache_drops_what_the_last_export_did_not_use(tmp_path):
    s = _scene()
    _write(s, tmp_path / "a.glb", True)
    before = len(gltf._piece_store)
    s.groups.pop()
    _write(s, tmp_path / "b.glb", True)
    assert len(gltf._piece_store) < before


def test_without_the_context_nothing_is_kept(tmp_path):
    _write(_scene(), tmp_path / "a.glb", False)
    assert not gltf._piece_store


# ---- pieces: what a live Blender is sent when only part of a big model changed -----------------

def _big_container(n=70):
    """One group holding ``n`` groups (more than ``gltf.PIECE_GROUPS``)."""
    s = Scene()
    outer = Group(Mesh(), "outer")
    for i in range(n):
        child = Group(_box(float(i * 2)), f"child{i}")
        outer.children.append(child)
    s.groups.append(outer)
    return s, outer


def _tagged_export(scene, path, **kw):
    with gltf.cached_pieces(tag=True):
        gltf.save_glb(scene, path, **kw)
        return {k: (dict(v) if isinstance(v, dict) else v) for k, v in gltf.last_export.items()}


def test_a_big_group_is_cut_into_pieces_and_a_change_touches_one(tmp_path):
    s, outer = _big_container()
    first = _tagged_export(s, tmp_path / "a.glb")
    assert len(first["pieces"]) == len(outer.children)            # the empty container has no piece of its own
    victim = outer.children[5]
    v = victim.mesh.faces[0].loop[0]
    v.position = v.position + V(0.0, 0.0, 1.0)
    second = _tagged_export(s, tmp_path / "b.glb")
    changed = [p for p, sig in second["pieces"].items() if first["pieces"].get(p) != sig]
    assert changed == [str(id(victim))]


def test_moving_a_container_changes_every_piece_that_hangs_from_it(tmp_path):
    s, outer = _big_container()
    first = _tagged_export(s, tmp_path / "a.glb")
    xf = QMatrix4x4()
    xf.translate(1, 0, 0)
    outer.xform = xf
    second = _tagged_export(s, tmp_path / "b.glb")
    assert all(first["pieces"][p] != second["pieces"][p] for p in first["pieces"])


def test_the_file_of_changed_pieces_holds_only_them_in_their_place(tmp_path):
    from formats.glb import read_triangles
    s, outer = _big_container()
    xf = QMatrix4x4()
    xf.translate(0, 10, 0)
    outer.xform = xf
    full = _tagged_export(s, tmp_path / "a.glb")
    pid = str(id(outer.children[3]))
    with gltf.cached_pieces(tag=True):
        gltf.save_glb(s, tmp_path / "all.glb")
        gltf.save_glb(s, tmp_path / "d.glb", only=set(), starts=[gltf.last_export["owners"][pid]])
    batches, js = read_triangles(tmp_path / "d.glb")
    tris = batches[0][0]
    assert len(js["nodes"]) == 1 and js["nodes"][0]["extras"]["ingetrazo_piece"] == pid
    ys = {round(float(y), 3) for y in tris.reshape(-1, 3)[:, 1]}
    assert min(ys) > 5.0 or max(ys) > 5.0                         # carries the container's place (in glTF, -z is y: just not at the origin)


def test_pieces_are_not_told_without_the_tag(tmp_path):
    s, _outer = _big_container()
    gltf.last_export.clear()
    with gltf.cached_pieces():
        gltf.save_glb(s, tmp_path / "a.glb")
    assert not gltf.last_export
