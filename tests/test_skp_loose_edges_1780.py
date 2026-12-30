"""#1780: the .skp helper an extension reads loose lines with keeps its shape.

0.6.4 taught ``formats.skp_openskp._loose_edge_segments`` to hand back the
face-bound edges that carry a tag too, as ``(a, b, layer)``. The extension
«Parametric components from .skp» unpacks every entry as ``a, b``: on any
file with a tagged edge its build raised, the import command rolled back and
the user saw «0 components» and an empty scene. Without ``tagged=True`` the
helper gives plain pairs of loose lines again; the importer asks for more.
"""
from types import SimpleNamespace as NS

from PySide6.QtGui import QMatrix4x4

from formats import skp_openskp as so


def _definition():
    v = {i: NS(x=float(x), y=float(y), z=0.0)
         for i, (x, y) in enumerate([(0, 0), (10, 0), (10, 10), (0, 10),
                                     (20, 0), (30, 0), (40, 0), (50, 0)])}
    edges = {
        # the square face's ring: one edge on a tag of its own
        1: NS(v1_id=0, v2_id=1, layer="Ejes", hidden=False),
        2: NS(v1_id=1, v2_id=2, layer=None, hidden=False),
        3: NS(v1_id=2, v2_id=3, layer=None, hidden=False),
        4: NS(v1_id=3, v2_id=0, layer=None, hidden=False),
        # loose lines, one tagged
        5: NS(v1_id=4, v2_id=5, layer=None, hidden=False),
        6: NS(v1_id=6, v2_id=7, layer="Cotas", hidden=False),
    }
    face = NS(loops=[[(1, True), (2, True), (3, True), (4, True)]])
    return NS(vertices=v, edges=edges, faces={1: face})


def test_default_gives_plain_pairs_of_loose_lines():
    out = []
    so._loose_edge_segments(_definition(), QMatrix4x4(), out)
    assert len(out) == 2
    for seg in out:
        a, b = seg                      # what extensions unpack
        assert len(a) == 3 and len(b) == 3
    xs = sorted(round(seg[0][0] / 0.0254) for seg in out)
    assert xs == [20, 40]               # the face's tagged edge is not loose


def test_importer_still_gets_tagged_edges_with_their_layer():
    out = []
    so._loose_edge_segments(_definition(), QMatrix4x4(), out, tagged=True)
    by_start = {round(seg[0][0] / 0.0254): seg for seg in out}
    assert sorted(by_start) == [0, 20, 40]
    assert by_start[0][2] == "Ejes"
    assert len(by_start[20]) == 2
    assert by_start[40][2] == "Cotas"


def test_cache_serves_both_readings():
    defn = _definition()
    first, tagged, again = [], [], []
    so._loose_edge_segments(defn, QMatrix4x4(), first)
    so._loose_edge_segments(defn, QMatrix4x4(), tagged, tagged=True)
    so._loose_edge_segments(defn, QMatrix4x4(), again)
    assert len(first) == len(again) == 2 and len(tagged) == 3
    assert all(len(seg) == 2 for seg in again)
