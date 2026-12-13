# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Linked COPC point clouds (#1920, PR 4a): georef/copc_cloud.py,
georef/copc_loader.py, views/viewport/streamed_clouds.py.

* A COPC file is LINKED, not copied: the import reads its header and index,
  the document stores the link (relative and absolute) and the header,
  never a point.
* Opening a document looks for the files off the UI thread: the relative
  path first, then the absolute one; one not found, unreadable, or on
  another computer of the network keeps its cloud, its box drawn, and is
  saved back as it was. «Relocate…» points it at its file again, one undo
  step.
* Nodes are decoded on the loader's thread and drawn node by node, one GPU
  buffer a node. Which nodes each view picks for its camera is
  tests/test_copc_stream.py's (PR 4b); a view with no camera, or a reader
  that cannot pick (this file's fake), draws the overview — the coarsest
  whole levels, up to 3 M points.

Most tests use a FAKE engine (``_FakeMod``: a reader of small text files
naming a data set), so they run where the Rust module is not built — as in
CI. Those at the end read real COPC files written by the module's test
writer (``_copc_write_fixture``) and skip without it. The NodeBuffers
bookkeeping is tested with stand-in buffers; one test draws in a real GL
view and skips where Qt has none (offscreen on Windows)."""
from __future__ import annotations

import os
import shutil
import threading
import time

os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")

import numpy as np  # noqa: E402
import pytest  # noqa: E402
from PySide6.QtCore import QCoreApplication, QEvent  # noqa: E402
from PySide6.QtGui import QVector3D  # noqa: E402
from PySide6.QtWidgets import QApplication  # noqa: E402

from core import _native  # noqa: E402
from core.history import (AddPointCloudCommand, History,  # noqa: E402
                          RelinkPointCloudCommand, RemovePointCloudsCommand,
                          SetPointCloudDisplayCommand,
                          TransformPointCloudsCommand)
from core.layers import POINT_CLOUD_LAYER  # noqa: E402
from core.scene import Scene  # noqa: E402
from formats import igz  # noqa: E402
from georef import copc_cloud as cc  # noqa: E402
from georef import copc_loader as cl  # noqa: E402
from georef import pointcloud as pc  # noqa: E402
from tests.test_point_cloud_transform import _viewport_double  # noqa: E402
from views.viewport import streamed_clouds as vsc  # noqa: E402

_app = QApplication.instance() or QApplication([])

#: Surveyed coordinates, far from the origin: the import takes the survey
#: offset off (formats.recenter.survey_offset).
ORIGIN = np.array([500_000.0, 4_000_000.0, 100.0])


# ---- A fake engine ------------------------------------------------------------------

class _FakeCopcError(ValueError):
    def __init__(self, kind, message, node=None):
        super().__init__(message)
        self.kind = kind
        self.node = node


class _DataSet:
    """A COPC file's contents: ``nodes`` is ``[(key, xyz float64 (n, 3))]``
    in key order (level, x, y, z)."""

    def __init__(self, nodes, rgb=(255, 0, 255), bad=()):
        self.nodes = sorted(nodes, key=lambda kn: tuple(kn[0]))
        self.rgb = rgb
        self.bad = set(bad)
        allxyz = np.concatenate([xyz for _k, xyz in self.nodes if len(xyz)])
        self.lo = allxyz.min(axis=0)
        self.hi = allxyz.max(axis=0)
        self.count = sum(len(xyz) for _k, xyz in self.nodes)


#: Data sets by name; a fake file holds its data set's name.
_SETS: dict = {}


class _FakeReader:
    """``ingetrazo_core.CopcReader`` as georef/copc_cloud.py uses it."""

    decoded: list = []          # (thread, node) of every node decoded
    opened: list = []           # paths opened

    def __init__(self, path):
        with open(path, encoding="utf-8") as f:      # FileNotFoundError
            name = f.read().strip()
        if name not in _SETS:
            raise _FakeCopcError("not_copc", f"{path}: not a COPC file")
        type(self).opened.append(str(path))
        self.data = _SETS[name]

    @property
    def info(self):
        d = self.data
        return {"min": tuple(d.lo), "max": tuple(d.hi),
                "point_count": d.count, "center": tuple((d.lo + d.hi) / 2),
                "halfsize": float((d.hi - d.lo).max() / 2), "spacing": 1.0,
                "file_size": 1234}

    def point_attributes(self):
        return {"colors": self.data.rgb is not None, "color_bits": 8,
                "intensity": True}

    def hierarchy(self):
        keys = np.array([k for k, _xyz in self.data.nodes], dtype=np.int32)
        counts = np.array([len(xyz) for _k, xyz in self.data.nodes],
                          dtype=np.int64)
        zeros = np.zeros(len(keys), dtype=np.int64)
        return keys, zeros, zeros, counts

    def decode_many(self, nodes, survey_offset=None, *, errors="raise"):
        out = []
        for node in nodes:
            if node in self.data.bad and errors == "raise":
                raise _FakeCopcError("corrupt_chunk", f"node {node} damaged",
                                     node=node)
        for node in nodes:
            if node in self.data.bad:
                out.append(_FakeCopcError("corrupt_chunk",
                                          f"node {node} damaged", node=node))
                continue
            type(self).decoded.append((threading.current_thread(), node))
            xyz = self.data.nodes[node][1]
            if survey_offset is not None:
                xyz = xyz - np.asarray(survey_offset, dtype=np.float64)
            n = len(xyz)
            colors = (None if self.data.rgb is None else
                      np.tile(np.array([self.data.rgb], np.uint8), (n, 1)))
            out.append((xyz.astype(np.float32), colors,
                        np.linspace(0, 1, n, dtype=np.float32),
                        np.zeros(n, np.uint8)))
        return out

    def decode(self, node, survey_offset=None):
        return self.decode_many([node], survey_offset)[0]


class _FakeMod:
    CopcReader = _FakeReader


def _square(n, centre, side=1.0, z=0.0):
    """``n × n`` points on a square of ``side`` metres about ``centre``
    (local x, y), at height ``z``, in FILE coordinates."""
    t = np.linspace(-side / 2, side / 2, n)
    xs, ys = np.meshgrid(t, t)
    xyz = np.stack([xs.ravel() + centre[0], ys.ravel() + centre[1],
                    np.full(n * n, z)], axis=1)
    return xyz + ORIGIN


def _octree(levels=3, n=4):
    """A data set of ``levels`` levels: 1, 2, 4… nodes, ``n × n`` points
    each, all about local (5, 5) — the middle of the test view — with
    the whole set inside local (2..8, 2..8, 0..1)."""
    nodes = []
    for level in range(levels):
        for i in range(2 ** level):
            xyz = _square(n, (5.0, 5.0), side=1.0, z=0.1 * level)
            nodes.append(((level, i, 0, 0), xyz))
    corners = np.array([[2.0, 2.0, 0.0], [8.0, 8.0, 1.0]]) + ORIGIN
    nodes.append(((levels, 0, 0, 0), corners))
    return nodes


def _write(path, name, nodes, **kw):
    """A fake COPC file at ``path`` for the data set ``name``."""
    _SETS[name] = _DataSet(nodes, **kw)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(name, encoding="utf-8")
    return path


@pytest.fixture
def fake(monkeypatch):
    """The fake engine in place of the Rust module; the application's
    loader idle before and after."""
    monkeypatch.setattr(cc, "engine", lambda: _FakeMod)
    _FakeReader.decoded = []
    _FakeReader.opened = []
    _settle(cl.copc_loader())
    yield _FakeMod
    _settle(cl.copc_loader())


def _settle(loader, timeout=10.0):
    """Wait until ``loader`` has nothing waiting nor under way, its answers
    delivered on this (the UI) thread."""
    end = time.time() + timeout
    while True:
        _app.processEvents()
        if not loader.busy():
            break
        assert time.time() < end, "the loader never finished"
        time.sleep(0.005)
    for _ in range(3):
        _app.processEvents()


def _resolve(clouds, loader=None):
    """Look for the clouds' files and wait for the answer."""
    loader = loader or cl.copc_loader()
    got = []
    loader.resolve(clouds, done=got.append)
    end = time.time() + 10
    while not got:
        assert time.time() < end, "no answer"
        _app.processEvents()
        time.sleep(0.005)
    return got[0]


def _overview(cloud, loader=None, owner="overview"):
    """Ask for ``cloud``'s overview under ``owner`` (as a view with no
    camera does); returns the loader."""
    loader = loader or cl.copc_loader()
    loader.want(owner, cloud, [int(n) for n in cloud.overview])
    return loader


def _linked(tmp_path, name="scan", nodes=None, **kw):
    """A linked cloud, imported with ``ORIGIN`` as the survey offset (as
    when another cloud of the document set it): local = file − ORIGIN."""
    path = _write(tmp_path / "scans" / f"{name}.copc.laz", name,
                  nodes or _octree(), **kw)
    return cc.load_or_link(path, 1000, offset=tuple(ORIGIN))


# ---- Import --------------------------------------------------------------------------

def test_import_links_a_copc_file_and_reads_none_of_its_points(fake, tmp_path):
    path = _write(tmp_path / "scans" / "scan.copc.laz", "scan", _octree())
    cloud = cc.load_or_link(path, 1000)
    assert isinstance(cloud, cc.LinkedPointCloud) and cloud.streamed
    assert isinstance(cloud, pc.CloudBase)
    assert cloud.status == cc.READY and cloud.reader is not None
    assert _FakeReader.decoded == []                # the index only
    assert cloud.resident == {}
    # Its own survey offset: whole metres of its box's low corner.
    assert cloud.offset == tuple(float(int(c)) for c in ORIGIN + (2, 2, 0))
    # The box is there before a point is: the header's, less the offset.
    lo, hi = cloud.bounds()
    assert np.allclose(lo, [0.0, 0.0, 0.0]) and np.allclose(hi, [6, 6, 1])
    assert cloud.point_count == _SETS["scan"].count
    assert cloud.name == "scan" and cloud.color_mode == "rgb"
    assert not cloud.thinned


def test_a_second_cloud_takes_the_first_ones_offset(fake, tmp_path):
    path = _write(tmp_path / "b.copc.laz", "b", _octree())
    cloud = cc.load_or_link(path, 1000, offset=(499_000.0, 3_999_000.0, 0.0))
    assert cloud.offset == (499_000.0, 3_999_000.0, 0.0)


def test_other_files_are_still_read_whole(fake, tmp_path):
    from tests.test_point_clouds import _grid, write_las
    las = tmp_path / "plain.las"
    write_las(las, _grid(5))
    cloud = cc.load_or_link(las, 1000)
    assert isinstance(cloud, pc.PointCloud) and not cloud.streamed
    # A .laz that is not COPC goes the old way, and is refused there.
    other = tmp_path / "other.laz"
    other.write_text("not a data set", encoding="utf-8")
    with pytest.raises(pc.PointCloudError):
        cc.load_or_link(other, 1000)


def test_a_damaged_copc_file_is_refused_with_its_reason(fake, tmp_path,
                                                         monkeypatch):
    path = _write(tmp_path / "bad.copc.laz", "bad", _octree())

    def broken(_path):
        raise _FakeCopcError("truncated", "the file ends early")

    monkeypatch.setattr(_FakeMod, "CopcReader", broken)
    with pytest.raises(pc.PointCloudError) as err:
        cc.load_or_link(path, 1000)
    assert "ends early" in str(err.value)
    assert err.value.template == "Could not read {file}: {error}"


def test_without_the_engine_a_copc_file_says_so(monkeypatch, tmp_path):
    monkeypatch.setattr(cc, "engine", lambda: None)
    path = tmp_path / "x.copc.laz"
    path.write_text("x", encoding="utf-8")
    with pytest.raises(cc.NoEngine) as err:
        cc.load_or_link(path, 1000)
    assert err.value.template == (
        "{name}: this build cannot read COPC point clouds")


# ---- The overview, off the UI thread -----------------------------------------------

def test_overview_takes_whole_levels_within_the_budget():
    keys = np.array([[0, 0, 0, 0], [1, 0, 0, 0], [1, 1, 0, 0],
                     [2, 0, 0, 0], [2, 1, 0, 0], [3, 0, 0, 0]], np.int32)
    counts = np.array([10, 20, 20, 50, 50, 100], np.int64)
    assert list(cc.overview_nodes(keys, counts, budget=150)) == [0, 1, 2,
                                                                3, 4]
    # Level 2 does not fit whole: none of it is taken (no half level).
    assert list(cc.overview_nodes(keys, counts, budget=100)) == [0, 1, 2]
    # The coarsest level with points comes whatever the budget.
    assert list(cc.overview_nodes(keys, counts, budget=1)) == [0]
    empty_root = np.array([0, 5, 5, 0, 0, 0], np.int64)
    assert list(cc.overview_nodes(keys, empty_root, budget=1)) == [1, 2]


def test_the_overview_is_decoded_off_the_ui_thread_once(fake, tmp_path):
    cloud = _linked(tmp_path)
    loader = _overview(cloud)
    _settle(loader)
    want = {int(n) for n in cloud.overview}
    assert set(cloud.resident) == want
    threads = {t for t, _n in _FakeReader.decoded}
    assert threads and threading.main_thread() not in threads
    assert sorted(n for _t, n in _FakeReader.decoded) == sorted(want)
    # Coloured there, with the file's ramps from its coarsest nodes.
    assert cloud.ramp_sample is not None
    for node in cloud.resident.values():
        assert node.rgba is not None and node.paint == cloud.paint()
        assert (node.rgba[:, :3] == (255, 0, 255)).all()
    # Asked again (another frame): nothing more is decoded.
    _overview(cloud)
    _settle(loader)
    assert len(_FakeReader.decoded) == len(want)


def test_a_damaged_node_is_set_aside_and_the_rest_come(fake, tmp_path,
                                                         caplog):
    cloud = _linked(tmp_path, bad={1})
    loader = _overview(cloud)
    _settle(loader)
    assert 1 not in cloud.resident and cloud.bad_nodes == {1}
    assert set(cloud.resident) == {int(n) for n in cloud.overview} - {1}
    _overview(cloud)
    assert loader.pending(cloud) == 0               # never asked again


def test_nodes_of_an_older_file_are_dropped(fake, tmp_path):
    cloud = _linked(tmp_path)
    other = cc.open_file(_write(tmp_path / "other.copc.laz", "other",
                                _octree(levels=2)))
    loader = _overview(cloud)
    cloud.attach(other)                 # relocated before they came
    _settle(loader)
    assert cloud.resident == {}
    _overview(cloud)
    _settle(loader)
    assert set(cloud.resident) == {int(n) for n in other.overview}


def test_a_new_request_of_an_owner_replaces_its_last(fake, tmp_path):
    cloud = _linked(tmp_path)
    loader = cl.CopcLoader()
    try:
        with loader._cv:                # held: nothing is taken meanwhile
            loader._closed = True       # (and the thread never starts)
        loader.want("view", cloud, [0, 1, 2])
        loader.want("view", cloud, [2, 3])
        assert loader.pending(cloud) == 2
        loader.want("other", cloud, [3, 4], prio=[9, 1])
        assert loader.pending(cloud) == 3
        loader.forget(cloud)
        assert loader.pending(cloud) == 0
    finally:
        loader.close()
        loader.deleteLater()


def test_colour_mode_recolours_without_decoding_again(fake, tmp_path):
    cloud = _linked(tmp_path)
    loader = _overview(cloud)
    _settle(loader)
    decoded = len(_FakeReader.decoded)
    cloud.color_mode = "elevation"
    paint = cloud.paint()
    assert paint[0] == "elevation"
    node = next(iter(cloud.resident.values()))
    rgba = node.colours(paint)
    assert not (rgba[:, :3] == (255, 0, 255)).all()
    assert len(_FakeReader.decoded) == decoded


# ---- Save, open, look for the file --------------------------------------------------

def _doc_with(cloud):
    scene = Scene()
    cloud.layer = POINT_CLOUD_LAYER
    History(scene).execute(AddPointCloudCommand(cloud))
    return scene


def _entries(path):
    """The document's point cloud entries, and its ZIP members (or None
    for a bare JSON document)."""
    import json
    import zipfile
    raw = path.read_bytes()
    if raw[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(path) as z:
            doc = json.loads(z.read("document.json"))
            members = z.namelist()
    else:
        doc, members = json.loads(raw), None
    return doc["scene"].get("point_clouds"), members


def test_save_keeps_the_link_and_header_never_the_points(fake, tmp_path):
    cloud = _linked(tmp_path)
    cloud.point_size = 5.0
    cloud.color_mode = "intensity"
    cloud.xform = TransformPointCloudsCommand.translation(
        QVector3D(1, 2, 0))
    scene = _doc_with(cloud)
    doc = tmp_path / "project.igz"
    igz.save_scene(scene, doc)
    (entry,), members = _entries(doc)
    assert members is None                  # nothing to carry: bare JSON
    assert entry["kind"] == "copc" and "data" not in entry
    assert entry["link"] == {"rel": "scans/scan.copc.laz",
                             "abs": str(tmp_path / "scans" / "scan.copc.laz")}
    assert entry["header"]["point_count"] == cloud.point_count

    back = Scene()
    igz.load_into(back, doc)
    (got,) = back.point_clouds
    assert isinstance(got, cc.LinkedPointCloud) and got.status == cc.PENDING
    assert got.offset == cloud.offset and got.point_size == 5.0
    assert got.color_mode == "intensity" and got.layer == POINT_CLOUD_LAYER
    assert np.allclose(got.xform, cloud.xform)
    assert np.allclose(got.bounds()[0], cloud.bounds()[0])
    assert _resolve([got]) == [got]
    assert got.status == cc.READY
    assert os.path.samefile(got.path, tmp_path / "scans" / "scan.copc.laz")


def test_an_embedded_cloud_beside_it_makes_a_container(fake, tmp_path):
    from tests.test_point_clouds import _grid
    cloud = _linked(tmp_path)
    scene = _doc_with(cloud)
    scene.point_clouds.append(pc.PointCloud(_grid(4)))      # embedded
    doc = tmp_path / "both.igz"
    igz.save_scene(scene, doc)
    entries, members = _entries(doc)
    assert members is not None
    assert [e.get("kind", "points") for e in entries] == ["copc", "points"]
    back = Scene()
    igz.load_into(back, doc)
    linked, embedded = back.point_clouds
    assert linked.streamed and not embedded.streamed
    assert embedded.point_count == 16


def test_the_relative_link_finds_the_file_after_the_folder_moved(fake,
                                                                 tmp_path):
    project = tmp_path / "project"
    cloud = _linked(project)
    igz.save_scene(_doc_with(cloud), project / "doc.igz")
    moved = tmp_path / "moved"
    shutil.move(str(project), str(moved))
    back = Scene()
    igz.load_into(back, moved / "doc.igz")
    (got,) = back.point_clouds
    _resolve([got])
    assert got.status == cc.READY
    assert os.path.samefile(got.path, moved / "scans" / "scan.copc.laz")


def test_the_absolute_path_is_tried_when_the_relative_one_fails(fake,
                                                                tmp_path):
    cloud = _linked(tmp_path / "data")
    igz.save_scene(_doc_with(cloud), tmp_path / "data" / "doc.igz")
    away = tmp_path / "elsewhere"
    away.mkdir()
    shutil.copy(tmp_path / "data" / "doc.igz", away / "doc.igz")
    back = Scene()
    igz.load_into(back, away / "doc.igz")
    (got,) = back.point_clouds
    _resolve([got])
    assert got.status == cc.READY
    assert os.path.samefile(got.path,
                            tmp_path / "data" / "scans" / "scan.copc.laz")


def test_a_missing_file_keeps_its_cloud_and_is_saved_back_as_it_was(fake,
                                                                    tmp_path):
    cloud = _linked(tmp_path)
    doc = tmp_path / "doc.igz"
    igz.save_scene(_doc_with(cloud), doc)
    (before,), _m = _entries(doc)
    (tmp_path / "scans" / "scan.copc.laz").unlink()
    back = Scene()
    igz.load_into(back, doc)
    (got,) = back.point_clouds
    _resolve([got])
    assert got.status == cc.MISSING and got.reason == "not_found"
    assert got.status_text() == "scan: file not found"
    assert got.point_count == cloud.point_count        # its box stays
    assert np.allclose(got.bounds()[1], cloud.bounds()[1])
    igz.save_scene(back, doc)
    (after,), _m = _entries(doc)
    assert after == before


def test_save_as_writes_the_link_relative_to_the_new_folder(fake, tmp_path):
    cloud = _linked(tmp_path / "a")
    scene = _doc_with(cloud)
    igz.save_scene(scene, tmp_path / "a" / "doc.igz")
    target = tmp_path / "b" / "c"
    target.mkdir(parents=True)
    igz.save_scene(scene, target / "doc.igz")
    (entry,), _m = _entries(target / "doc.igz")
    assert entry["link"]["rel"] == "../../a/scans/scan.copc.laz"


def test_a_missing_files_link_follows_a_save_as_too(fake, tmp_path):
    cloud = _linked(tmp_path / "a")
    igz.save_scene(_doc_with(cloud), tmp_path / "a" / "doc.igz")
    (tmp_path / "a" / "scans" / "scan.copc.laz").unlink()
    back = Scene()
    igz.load_into(back, tmp_path / "a" / "doc.igz")
    _resolve(back.point_clouds)
    (tmp_path / "b").mkdir()
    igz.save_scene(back, tmp_path / "b" / "doc.igz")
    (entry,), _m = _entries(tmp_path / "b" / "doc.igz")
    # Still the file it was, from where the document is now.
    assert entry["link"]["rel"] == "../a/scans/scan.copc.laz"


def test_the_auto_save_writes_links_against_the_document_folder(
        fake, tmp_path, monkeypatch):
    from core import autosave
    # Slots of its own (as test_autosave's): none left for a window to
    # offer to recover.
    slots = tmp_path / "autosave"
    slots.mkdir()
    monkeypatch.setattr(autosave, "autosave_dir", lambda: slots)
    cloud = _linked(tmp_path / "work")
    scene = _doc_with(cloud)
    doc = tmp_path / "work" / "doc.igz"
    slot = autosave.write(scene, doc)
    (entry,), _m = _entries(slot)
    assert entry["link"]["rel"] == "scans/scan.copc.laz"
    # Recovered in the document's place: the file found from there.
    back = Scene()
    igz.load_into(back, slot, link_dir=doc.parent)
    _resolve(back.point_clouds)
    assert back.point_clouds[0].status == cc.READY
    # Never saved: the absolute path only.
    slot = autosave.write(scene, None, untitled=7)
    (entry,), _m = _entries(slot)
    assert "rel" not in entry["link"] and entry["link"]["abs"]


def test_without_the_engine_a_linked_cloud_is_kept_like_a_missing_one(
        tmp_path, monkeypatch):
    monkeypatch.setattr(cc, "engine", lambda: _FakeMod)
    cloud = _linked(tmp_path)
    doc = tmp_path / "doc.igz"
    igz.save_scene(_doc_with(cloud), doc)
    (before,), _m = _entries(doc)
    monkeypatch.setattr(cc, "engine", lambda: None)
    back = Scene()
    igz.load_into(back, doc)
    got = []
    cl.copc_loader().resolve(back.point_clouds, done=got.append)
    assert got == [back.point_clouds]               # at once
    (cloud,) = back.point_clouds
    assert cloud.status == cc.NO_ENGINE
    assert "cannot read COPC" in cloud.status_text()
    igz.save_scene(back, doc)
    (after,), _m = _entries(doc)
    assert after == before


def test_a_linked_entry_has_no_member_for_an_older_build_to_read(tmp_path):
    """An older build's ``unpack_clouds`` (PR 3) reads ``entry["data"]``
    and leaves out an entry whose member it cannot read: a linked entry
    has none, so the older build opens the document without it."""
    entry = {"kind": "copc", "name": "x", "link": {"abs": "C:/x.copc.laz"},
             "header": {"min": [0, 0, 0], "max": [1, 1, 1],
                        "point_count": 3}}
    assert "data" not in entry
    # This build reads it as a link, not looked for yet.
    (cloud,) = pc.unpack_clouds([entry], lambda _m: b"")
    assert cloud.streamed and cloud.status == cc.PENDING


def test_a_broken_entry_is_left_out_not_the_document(tmp_path):
    entries = [{"kind": "copc", "link": {"abs": "C:/x.copc.laz"}},
               {"kind": "copc", "header": {"min": [0, 0, 0],
                                           "max": [1, 1, 1]}},
               {"kind": "copc", "link": "nope", "header": {}}]
    assert pc.unpack_clouds(entries, lambda _m: b"") == []


# ---- Network paths -------------------------------------------------------------------

@pytest.mark.parametrize("path,host", [
    (r"\\server\share\scan.copc.laz", "server"),
    ("//Server/share/scan.copc.laz", "server"),
    (r"\\?\UNC\server\share\scan.copc.laz", "server"),
    (r"\\?\C:\data\scan.copc.laz", None),
    (r"C:\data\scan.copc.laz", None),
    ("/home/me/scan.copc.laz", None),
    ("", None),
])
def test_network_host(path, host):
    assert cc.network_host(path) == host


def test_a_link_on_another_computer_is_not_followed(tmp_path):
    tried = []

    def open_fn(path):
        tried.append(path)
        raise FileNotFoundError(path)

    entry = {"kind": "copc", "name": "far",
             "link": {"abs": r"\\server\share\far.copc.laz"},
             "header": {"min": [0, 0, 0], "max": [1, 1, 1],
                        "point_count": 3}}
    (cloud,) = pc.unpack_clouds([entry], lambda _m: b"", tmp_path)
    loader = cl.CopcLoader(open_fn=open_fn)
    try:
        _resolve([cloud], loader)
    finally:
        loader.close(wait=2)
    assert tried == []                      # never even looked at
    assert cloud.status == cc.NETWORK
    assert "another computer" in cloud.status_text()
    # A document opened from that same computer follows it.
    (cloud,) = pc.unpack_clouds([entry], lambda _m: b"",
                                r"\\server\share\docs")
    loader = cl.CopcLoader(open_fn=open_fn)
    try:
        _resolve([cloud], loader)
    finally:
        loader.close(wait=2)
    assert tried == [r"\\server\share\far.copc.laz"]
    assert cloud.status == cc.MISSING


def test_a_relative_link_must_stay_relative():
    assert cc.joined_link("C:/docs", "C:/elsewhere/x.copc.laz") is None
    assert cc.joined_link("C:/docs", r"\\server\share\x.copc.laz") is None
    assert cc.joined_link(None, "x.copc.laz") is None
    assert cc.joined_link("C:/docs", "scans/x.copc.laz") == os.path.normpath(
        "C:/docs/scans/x.copc.laz")


# ---- Relocate, move, remove, undo ----------------------------------------------------

def _missing(tmp_path):
    cloud = _linked(tmp_path)
    doc = tmp_path / "doc.igz"
    igz.save_scene(_doc_with(cloud), doc)
    (tmp_path / "scans" / "scan.copc.laz").unlink()
    scene = Scene()
    igz.load_into(scene, doc)
    _resolve(scene.point_clouds)
    return scene, scene.point_clouds[0]


def test_relocate_is_one_undo_step(fake, tmp_path):
    scene, cloud = _missing(tmp_path)
    history = History(scene)
    found = _write(tmp_path / "found" / "scan2.copc.laz", "scan", _octree())
    offset, header_box = cloud.offset, cloud.bounds()
    history.execute(RelinkPointCloudCommand(cloud, cc.open_file(found)))
    assert cloud.status == cc.READY
    assert os.path.samefile(cloud.path, found)
    assert cloud.offset == offset                   # the document's still
    assert np.allclose(cloud.bounds()[0], header_box[0])
    _settle(_overview(cloud))
    nodes = dict(cloud.resident)
    assert nodes
    history.undo()
    assert cloud.status == cc.MISSING and cloud.resident == {}
    assert cloud.path == str(tmp_path / "scans" / "scan.copc.laz")
    decoded = len(_FakeReader.decoded)
    history.redo()
    assert cloud.status == cc.READY and cloud.resident == nodes
    assert len(_FakeReader.decoded) == decoded      # nothing read again
    # Saved now, the link is the new file's.
    igz.save_scene(scene, tmp_path / "doc.igz")
    (entry,), _m = _entries(tmp_path / "doc.igz")
    assert entry["link"]["rel"] == "found/scan2.copc.laz"


def test_move_remove_and_undo(fake, tmp_path):
    cloud = _linked(tmp_path)
    scene = Scene()
    history = History(scene)
    history.execute(AddPointCloudCommand(cloud))
    lo = np.array(cloud.world_bounds()[0])
    history.execute(TransformPointCloudsCommand(
        [cloud], TransformPointCloudsCommand.translation(
            QVector3D(10, 0, 0))))
    assert np.allclose(cloud.world_bounds()[0], lo + (10, 0, 0))
    history.execute(SetPointCloudDisplayCommand([cloud],
                                                color_mode="elevation"))
    history.execute(RemovePointCloudsCommand([cloud]))
    assert scene.point_clouds == []
    history.undo()
    assert scene.point_clouds == [cloud]
    history.undo()
    assert cloud.color_mode == "rgb"
    history.undo()
    assert np.allclose(cloud.world_bounds()[0], lo)


def test_the_tools_take_a_linked_cloud(fake, tmp_path):
    from tools.move import selected_clouds
    cloud = _linked(tmp_path)
    scene = Scene()
    History(scene).execute(AddPointCloudCommand(cloud))
    scene.selection.add(cloud)
    assert selected_clouds(scene) == [cloud]


# ---- Picking -------------------------------------------------------------------------

def _view_of(scene):
    """The plan view double of test_point_cloud_transform with the linked
    clouds' mixin: 200 px over local (0..10, 0..10)."""
    base = type(_viewport_double(scene))

    class _VP(vsc.StreamedCloudMixin, base):
        def _clip_segment_front(self, a, b):
            return a, b

    return _VP()


def test_a_click_picks_a_linked_cloud_on_its_points_not_through_a_lock(
        fake, tmp_path):
    cloud = _linked(tmp_path)
    scene = Scene()
    history = History(scene)
    cloud.layer = POINT_CLOUD_LAYER
    history.execute(AddPointCloudCommand(cloud))     # made locked
    vp = _view_of(scene)
    _settle(_overview(cloud))
    assert vp.pick_point_cloud(100, 100) is None     # locked
    scene.layer(POINT_CLOUD_LAYER).locked = False
    assert vp.pick_point_cloud(100, 100) is cloud
    assert vp.pick_point_cloud(5, 5) is None         # nothing there
    # The hover snaps to the same points (tests/test_copc_snap.py): here,
    # no frame drawn, those in memory.
    assert vp._point_cloud_snap(100, 100) is not None
    assert vp._point_cloud_snap(5, 5) is None
    vp._forget_cursor(now=True)


def test_a_click_on_a_lost_clouds_box_picks_it(fake, tmp_path):
    scene, cloud = _missing(tmp_path)
    scene.layer(POINT_CLOUD_LAYER).locked = False
    vp = _view_of(scene)
    # Its box spans local 2..8: the left side is at x = 40 px.
    assert vp.pick_point_cloud(41, 100) is cloud
    assert vp.pick_point_cloud(100, 100) is None     # inside: no points


def test_a_lost_clouds_box_is_drawn_with_its_reason(fake, tmp_path):
    from PySide6.QtGui import QImage, QPainter
    scene, cloud = _missing(tmp_path)
    vp = _view_of(scene)
    vp._modeling_color = lambda _key: (0.9, 0.12, 0.12)
    drawn = []
    image = QImage(200, 200, QImage.Format_RGBA8888)
    painter = QPainter(image)
    real = painter.drawText

    def draw_text(*a):
        drawn.append(a[-1])
        return real(*a)

    painter.drawText = draw_text
    try:
        vp._draw_cloud_outlines(painter)
    finally:
        painter.end()
    assert drawn == ["scan: file not found"]


# ---- The GPU: one buffer a node -----------------------------------------------------

class _Buffer:
    """A ``QOpenGLBuffer`` that keeps what it was sent and written."""

    def __init__(self):
        self.sent = []
        self.written = []
        self.alive = True

    def bind(self):
        pass

    def release(self):
        pass

    def allocate(self, data, count):
        assert self.alive
        self.sent.append(bytes(np.ascontiguousarray(data).view(np.uint8)
                               .reshape(-1)[:count]))

    def write(self, offset, data, count):
        assert self.alive
        self.written.append((offset, count))

    def destroy(self):
        self.alive = False


class _VAO:
    made = 0

    def __init__(self, _parent=None):
        type(self).made += 1

    def create(self):
        return True

    def bind(self):
        pass

    def release(self):
        pass

    def destroy(self):
        pass


class _Any:
    def __getattr__(self, _name):
        return lambda *a, **k: None


@pytest.fixture
def stand_ins(monkeypatch):
    made = []

    def new_buffer():
        buf = _Buffer()
        made.append(buf)
        return buf

    monkeypatch.setattr(vsc, "_new_buffer", new_buffer)
    monkeypatch.setattr(vsc, "QOpenGLVertexArrayObject", _VAO)
    _VAO.made = 0
    return made


def _gpu_view(scene, store):
    from views.viewport.pointclouds import PointCloudMixin

    class _VP(vsc.StreamedCloudMixin, PointCloudMixin):
        _gl = _Any()
        _program = _Any()

        def __init__(self):
            self.scene = scene

        def _node_buffers(self):
            self._stream_store = store
            return store

        def _ensure_cloud_program(self):
            self._cloud_locs = {"mvp": 0, "size": 0, "round": 0,
                                "count": 0, "planes": []}
            return _Any()

        def update(self):
            pass

    return _VP()


def test_each_node_is_sent_once_and_a_colour_mode_writes_colours_only(
        fake, tmp_path, stand_ins):
    cloud = _linked(tmp_path)
    scene = Scene()
    History(scene).execute(AddPointCloudCommand(cloud))
    store = vsc.NodeBuffers()
    vp, other = _gpu_view(scene, store), _gpu_view(scene, store)
    vp._render_point_clouds(None)            # asks for the overview
    _settle(cl.copc_loader())
    nodes = [n for n in cloud.resident.values() if n.count]
    for view in (vp, other, vp):
        view._render_point_clouds(None)
    assert len(stand_ins) == len(nodes) == len(store)
    assert store.sent["positions"] == len(nodes)     # one copy, two views
    assert _VAO.made == 2                            # one VAO per view
    n0 = nodes[0]
    sent = stand_ins[0].sent[0]
    assert len(sent) == 16 * n0.count
    assert np.frombuffer(sent[:12 * n0.count], np.float32).reshape(
        -1, 3).tolist() == n0.positions.tolist()
    # Another colour mode: the colour block of each node, nothing else.
    SetPointCloudDisplayCommand([cloud], color_mode="elevation").do(scene)
    vp._render_point_clouds(None)
    other._render_point_clouds(None)
    assert store.sent["positions"] == len(nodes)
    assert store.sent["colours"] == 2 * len(nodes)
    for buf, node in zip(stand_ins, nodes):
        assert buf.written == [(12 * node.count, 4 * node.count)]


def test_a_nodes_buffer_goes_with_its_cloud(fake, tmp_path, stand_ins):
    cloud = _linked(tmp_path)
    scene = Scene()
    history = History(scene)
    history.execute(AddPointCloudCommand(cloud))
    store = vsc.NodeBuffers()
    vp = _gpu_view(scene, store)
    vp._render_point_clouds(None)
    _settle(cl.copc_loader())
    vp._render_point_clouds(None)
    assert len(store) and all(b.alive for b in stand_ins)
    history.execute(RemovePointCloudsCommand([cloud]))
    vp._render_point_clouds(None)
    assert len(store) == 0 and not any(b.alive for b in stand_ins)
    # Back, and relocated: the old file's nodes go, the new file's come.
    history.undo()
    vp._render_point_clouds(None)
    assert len(store)
    held = list(stand_ins)
    other = _write(tmp_path / "other.copc.laz", "other", _octree(levels=2))
    history.execute(RelinkPointCloudCommand(cloud, cc.open_file(other)))
    vp._render_point_clouds(None)
    assert not any(b.alive for b in held)
    _settle(cl.copc_loader())
    vp._render_point_clouds(None)
    assert len(store) == len([n for n in cloud.resident.values() if n.count])


def test_a_node_that_cannot_be_sent_is_reported_once(fake, tmp_path,
                                                      monkeypatch, caplog):
    cloud = _linked(tmp_path)
    scene = Scene()
    History(scene).execute(AddPointCloudCommand(cloud))
    store = vsc.NodeBuffers()
    vp = _gpu_view(scene, store)
    vp._render_point_clouds(None)
    _settle(cl.copc_loader())

    def refused():
        raise RuntimeError("out of video memory")

    monkeypatch.setattr(vsc, "_new_buffer", refused)
    for _ in range(3):
        vp._render_point_clouds(None)
    assert len([r for r in caplog.records
                if "could not be drawn" in r.getMessage()]) == 1
    assert len(store) == 0


# ---- The window: import, open, Relocate… ------------------------------------------

@pytest.fixture
def window(fake):
    from views.main_window import MainWindow
    w = MainWindow()
    w.show()
    yield w
    for doc in list(w._documents):
        doc.saved_content = doc.viewport.scene.content_version
    w._saved_version = w.viewport.scene.version
    w.close()
    QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)


def test_the_window_links_an_imported_copc_file(window, tmp_path):
    path = _write(tmp_path / "scans" / "site.copc.laz", "site", _octree())
    assert window.import_point_cloud(path)
    (cloud,) = window.viewport.scene.point_clouds
    assert cloud.streamed and cloud.status == cc.READY
    assert "Linked, not copied" in window.statusBar().currentMessage()
    # Nothing decoded by the import: the views ask, at their next frame,
    # for the nodes their cameras need (tests/test_copc_stream.py) — here,
    # with a reader that cannot select, the overview; on a platform with
    # no GL (offscreen) no frame is drawn, and nothing asked.
    assert _FakeReader.decoded == []
    _settle(cl.copc_loader())
    assert set(cloud.resident) in (set(), {int(n) for n in cloud.overview})
    bm = window.georef_tray.base_map
    assert not bm._cloud_relocate.isEnabled()
    # The import's bar is gone for good: its progress came after the bar
    # was closed and showed it again, over the window (_read_off_ui).
    assert not window._progress_dlg.isVisible()
    assert QApplication.activeModalWidget() is None


def test_a_read_off_the_ui_thread_reports_its_progress_before_it_returns(
        window):
    """(Review) the end of a read reached the window's loop from the worker
    thread, ahead of the progress it had sent before: the progress came
    after the caller closed its bar and showed the bar again. A link reads
    only a header, so it nearly always did; repeated, the race shows."""
    for _ in range(20):
        said = []
        value, exc = window._read_off_ui(
            lambda: threading.get_ident(), lambda f, text: said.append(text))
        assert exc is None and value != threading.get_ident()
        assert said == ["Reading points…"]
    for _ in range(3):
        _app.processEvents()
    assert said == ["Reading points…"]


def test_the_window_reports_lost_links_and_relocates_them(window, tmp_path):
    cloud = _linked(tmp_path)
    doc = tmp_path / "doc.igz"
    igz.save_scene(_doc_with(cloud), doc)
    (tmp_path / "scans" / "scan.copc.laz").unlink()
    assert window.open_path(doc)
    end = time.time() + 10
    while (window.viewport.scene.point_clouds[0].status == cc.PENDING
           and time.time() < end):
        _app.processEvents()
        time.sleep(0.005)
    (got,) = window.viewport.scene.point_clouds
    assert got.status == cc.MISSING
    assert "Linked point clouds not opened: scan" in (
        window.statusBar().currentMessage())
    bm = window.georef_tray.base_map
    window.georef_tray.site.sync()
    assert bm._cloud_relocate.isEnabled()
    assert window.georef_tray.site.cloud_relocate.isEnabled()
    assert "file not found" in bm._cloud_links.text()
    found = _write(tmp_path / "new" / "scan.copc.laz", "scan", _octree())
    assert window.relocate_point_cloud(got, path=found)
    assert got.status == cc.READY
    assert not bm._cloud_relocate.isEnabled()
    window.viewport.history.undo()
    bm.sync_point_clouds()
    assert got.status == cc.MISSING and bm._cloud_relocate.isEnabled()


def test_relocating_to_a_file_that_is_not_copc_says_so(window, tmp_path,
                                                       monkeypatch):
    from PySide6.QtWidgets import QMessageBox
    scene, cloud = _missing(tmp_path)
    said = []
    monkeypatch.setattr(QMessageBox, "warning",
                        lambda *a, **k: said.append(a[2]))
    bad = tmp_path / "wrong.laz"
    bad.write_text("nothing", encoding="utf-8")
    assert not window.relocate_point_cloud(cloud, path=bad)
    assert said and "wrong.laz: the file cannot be read" in said[0]
    assert cloud.status == cc.MISSING


# ---- Real COPC files (the Rust module) ----------------------------------------------

@pytest.fixture
def mod():
    m = _native.available()
    if m is None or not hasattr(m, "CopcReader"):
        pytest.skip("native module with the COPC reader not built")
    return m


def _real_file(mod, path, n=6000, levels=3, seed=3):
    rng = np.random.default_rng(seed)
    xyz = ORIGIN + rng.random((n, 3)) * (40.0, 30.0, 5.0)
    nodes = mod._copc_write_fixture(
        str(path), xyz, rng.integers(0, levels + 1, n).astype(np.int32),
        point_format=7, offset=tuple(float(v) for v in ORIGIN),
        intensity=rng.integers(0, 65536, n).astype(np.uint16),
        rgb=np.tile(np.array([[65535, 0, 65535]], np.uint16), (n, 1)))
    return xyz, nodes


def test_a_real_copc_file_is_linked_and_its_overview_decoded(mod, tmp_path):
    path = tmp_path / "real.copc.laz"
    xyz, nodes = _real_file(mod, path)
    cloud = cc.load_or_link(path, 1000)
    assert cloud.streamed and cloud.status == cc.READY
    assert cloud.point_count == len(xyz) and cloud.color_mode == "rgb"
    assert cloud.offset == tuple(float(int(c)) for c in xyz.min(axis=0))
    loader = _overview(cloud)
    _settle(loader)
    assert set(cloud.resident) == {int(n) for n in cloud.overview}
    got = np.concatenate([n.positions for n in cloud.resident.values()])
    assert len(got) == sum(int(cloud.counts[n]) for n in cloud.overview)
    lo, hi = cloud.bounds()
    assert (got >= lo - 1e-3).all() and (got <= hi + 1e-3).all()
    node = next(iter(cloud.resident.values()))
    assert (node.colors == (255, 0, 255)).all()


def test_a_real_file_round_trips_through_a_document(mod, tmp_path):
    path = tmp_path / "scans" / "real.copc.laz"
    path.parent.mkdir()
    _real_file(mod, path, n=2000)
    cloud = cc.load_or_link(path, 1000)
    doc = tmp_path / "doc.igz"
    igz.save_scene(_doc_with(cloud), doc)
    back = Scene()
    igz.load_into(back, doc)
    (got,) = back.point_clouds
    _resolve([got])
    assert got.status == cc.READY and got.point_count == cloud.point_count
    assert got.offset == cloud.offset


def test_a_damaged_real_file_is_unreadable(mod, tmp_path):
    path = tmp_path / "real.copc.laz"
    _real_file(mod, path, n=2000)
    cloud = cc.load_or_link(path, 1000)
    doc = tmp_path / "doc.igz"
    igz.save_scene(_doc_with(cloud), doc)
    path.write_bytes(path.read_bytes()[:200])        # cut short
    back = Scene()
    igz.load_into(back, doc)
    _resolve(back.point_clouds)
    assert back.point_clouds[0].status == cc.UNREADABLE


# ---- Real GL --------------------------------------------------------------------------

def test_a_linked_cloud_is_drawn_in_a_real_view(fake, tmp_path):
    from PySide6.QtGui import QImage
    from tests.test_point_cloud_gpu_share import _gl_window
    w = _gl_window()
    try:
        scene = w.viewport.scene
        scene.show_axes = False
        cloud = _linked(tmp_path)
        cloud.layer = POINT_CLOUD_LAYER
        cloud.point_size = 6.0
        w.viewport.history.execute(AddPointCloudCommand(cloud))
        vp = w.viewport
        vp.camera.set_view("top")
        vp.camera.fit_to(QVector3D(4.0, 4.0, -0.1), QVector3D(6.0, 6.0, 0.4))

        # A picture asks for its nodes only with a policy that does
        # (views.viewport.export_detail): the composer's, which never waits.
        from views.viewport.export_detail import PreviewDetail
        preview = PreviewDetail()

        def magenta():
            image = vp.render_image(300, 250, overlays=False, linked=preview)
            image = image.convertToFormat(QImage.Format_RGBA8888)
            px = np.frombuffer(image.constBits(), dtype=np.uint8).reshape(
                (image.height(), image.bytesPerLine() // 4, 4))[
                    :, :image.width(), :3].astype(int)
            h, wd = px.shape[:2]
            block = px[h // 2 - 30:h // 2 + 30, wd // 2 - 30:wd // 2 + 30]
            block = block.reshape(-1, 3)
            return bool((np.abs(block - (255, 0, 255)).sum(axis=1)
                         < 40).any())

        magenta()                              # asks for the overview
        _settle(cl.copc_loader())
        assert cloud.resident
        assert magenta()
        store = vsc.node_buffers(vp.context())
        assert store is not None and store.holds(cloud)
    finally:
        for doc in list(w._documents):
            doc.saved_content = doc.viewport.scene.content_version
        w._saved_version = w.viewport.scene.version
        w.close()
        QCoreApplication.sendPostedEvents(None, QEvent.DeferredDelete)
