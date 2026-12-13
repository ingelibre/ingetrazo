# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Point clouds: a laser scan or a photogrammetric cloud to model over.

What a terrestrial scanner or a drone flight gives back before anyone turns
it into a mesh: millions of loose points, each with its position and, often,
its colour and the strength of the laser return (intensity). The surveyor of
an existing building, a heritage façade or a site under construction traces
the model on top of them.

Display-only, like the photogrammetric mesh (``georef.photomesh``): a cloud
is **never** part of ``Scene.mesh``. Millions of points are reference data to
trace over, not topology (invariant #4). Everything here is NumPy arrays
ready for one GL upload, and the snap asks this module for the point under
the cursor.

READERS
    LAS 1.0–1.4, uncompressed, point formats 0–10 (the scanner's own
    format); PLY, text or binary (what photogrammetry and most scan tools
    export); and the plain text layouts — XYZ / TXT / CSV / PTS, with or
    without intensity and colour columns. Compressed LAZ and E57 are
    refused with a message that says what to convert to.

THE PRECISION RULE
    A scan in UTM sits millions of metres from the origin, where single
    precision only tells whole metres apart. Coordinates are read in double
    precision and, past ``formats.recenter.RECENTER_BEYOND_M``, one offset in
    whole metres is subtracted before they become float32 — the same rule
    every importer follows. The offset is kept on the cloud so the real
    position is never lost, and a second cloud of the same survey reuses it
    so the two line up.

BIG CLOUDS
    A scanner station gives tens of millions of points. The reader keeps at
    most ``max_points`` of them, spread evenly over the file (a fixed seed:
    the same file always gives the same cloud), and says how many it read
    in total so the user is told the cloud was thinned.

PLACING A CLOUD (#1920)
    A cloud moves, turns and scales with the Move, Rotate and Scale tools
    through ONE matrix, ``PointCloud.xform``, the way a component instance
    does: the points themselves are never rewritten. Five million points
    pushed through a matrix on every drag frame, and compressed again on
    every save, would make a two-second wait of each nudge; the matrix is
    sixteen numbers, the GPU applies it for free, and the snap projects
    through it. The survey offset above is about the FILE's coordinates and
    stays as it was read; the matrix is where the user put the cloud, and
    the two are never mixed.

TWO KINDS OF CLOUD (#1920)
    What every cloud of a document has — its name, survey offset, layer,
    colour mode, point size, placement and the box that turns with it — is
    :class:`CloudBase`. :class:`PointCloud` holds its points in the
    document, read once from a LAS, PLY or text file. A COPC file
    (``.copc.laz``) is LINKED instead (``georef.copc_cloud.
    LinkedPointCloud``, ``streamed``): the document keeps where the file is,
    and its points come node by node from the file while the program runs.
    Such a cloud has no ``positions`` at all, so whatever reads them must
    ask ``streamed`` first — and a path that forgot fails loudly in tests.
"""
from __future__ import annotations

import io
import itertools
import re
import struct
import threading
from pathlib import Path, PurePath

import numpy as np

#: Default cap on the points kept from one file. Five million points are
#: 80 MB on the GPU (position + colour) and draw at interactive rates on an
#: integrated graphics chip; a full station is thinned to that.
DEFAULT_MAX_POINTS = 5_000_000

#: File suffixes the importer accepts.
SUFFIXES = (".las", ".ply", ".xyz", ".txt", ".csv", ".pts")

#: Colour modes, in the order the panel lists them.
COLOR_MODES = ("rgb", "elevation", "intensity", "single")

#: Coordinates beyond this (the Earth in millimetres is 1e10) are garbage.
_MAX_COORD = 1e12

#: Archive member holding a cloud's arrays (``{}`` is its index).
ENTRY = "pointclouds/cloud-{:02d}.npz"

#: The placement of a cloud nobody moved: where its file put it.
_IDENTITY = np.eye(4)

#: The eight corners of a box, as ``(lo or hi) per axis`` bits — corner
#: ``i`` takes ``hi`` on the axes whose bit (4 x, 2 y, 1 z) is set.
_CORNER_BITS = np.array([[(i >> 2) & 1, (i >> 1) & 1, i & 1]
                         for i in range(8)], dtype=bool)


class PointCloudError(ValueError):
    """A file that cannot be read as a point cloud; the message says why
    in words the user can act on.

    ``template`` is the English text with ``{name}`` fields and ``fields``
    their values, so the window can translate it (``tr(template,
    **fields)``); ``str()`` gives the English."""

    def __init__(self, template: str, **fields) -> None:
        self.template = template
        self.fields = fields
        super().__init__(template.format(**fields) if fields else template)


#: Numbers that name a cloud for as long as the program runs: what the
#: loader and the GPU store key a cloud's nodes by (``id()`` is reused).
_UIDS = itertools.count(1)


class CloudBase:
    """What every point cloud of a document has, wherever its points live.

    ``offset`` is the ``(x, y, z)`` in metres taken off the file's own
    coordinates (``None`` when it was read as it is).

    ``xform`` places the points in the scene: a ``(4, 4)`` float64 NumPy
    matrix, row-major as NumPy indexes it, acting on column vectors —
    ``world = xform @ (x, y, z, 1)``, the translation in ``xform[:3, 3]``.
    The identity until a tool moves the cloud. Everything that composes or
    snaps with it stays in double precision; only the GPU sees it in
    single, where the points are local metres already.

    What keeps a cloud from being clicked, and so from being moved, is its
    LAYER's lock, as for anything else in the document: the import puts a
    scan on ``core.layers.POINT_CLOUD_LAYER``, made locked, so an aligned
    scan does not jump because the user grabbed near it.

    The two kinds (see the module notes) share one list,
    ``Scene.point_clouds``, and everything that only places, hides, colours,
    removes or frames a cloud works on this class alone. What reads the
    points asks :attr:`streamed` first."""

    #: Whether the points come node by node from a linked file
    #: (``georef.copc_cloud.LinkedPointCloud``) instead of living here.
    streamed = False

    def __init__(self, *, name: str = "", offset=None) -> None:
        #: This cloud for as long as the program runs (see :data:`_UIDS`).
        self.uid = next(_UIDS)
        self.name = name
        self.offset = None if offset is None else tuple(map(float, offset))
        self.visible = True
        # A layer, exactly like a Group: hiding the layer hides the cloud
        # (``core.layers.layer_of`` reads this attribute).
        self.layer: str | None = None
        self.color_mode = "elevation"
        self.point_size = 2.0           # screen pixels
        #: Bumped whatever changes what the GPU holds (points or colours).
        #: NOT by a move: ``xform`` is not in it, so placing a cloud never
        #: uploads, re-indexes or recompresses its points.
        self.revision = 0
        #: Where the cloud is placed (see the class docstring).
        self.xform = _IDENTITY.copy()
        #: The elevation colours' "up", as of the last committed placement
        #: (see :meth:`settle_colours`): ``None`` while world Z orders the
        #: points the way local Z does.
        self._shade_row = None

    @property
    def transformed(self) -> bool:
        """Whether a tool has moved the cloud from where its file put it."""
        return not np.array_equal(self.xform, _IDENTITY)

    def bounds(self):
        """``(lo, hi)`` of the points in the cloud's OWN frame, before
        ``xform``, as NumPy ``(3,)`` arrays, or ``(None, None)``."""
        raise NotImplementedError

    def world_corners(self) -> np.ndarray | None:
        """The eight corners of :meth:`bounds` placed by ``xform``, as a
        ``(8, 3)`` float64 array (corner ``i`` as :data:`_CORNER_BITS`
        says), or ``None`` for an empty cloud: the box that turns with the
        cloud — what the selection draws, and what the Scale tool fits its
        own box around."""
        lo, hi = self.bounds()
        if lo is None:
            return None
        corners = np.where(_CORNER_BITS, np.asarray(hi, np.float64),
                           np.asarray(lo, np.float64))
        return self.to_world(corners)

    def world_bounds(self):
        """``(lo, hi)`` of the cloud where it is placed, world-aligned —
        the box of :meth:`world_corners` — as NumPy ``(3,)`` float64
        arrays, or ``(None, None)``. What Zoom Extents and Zoom Selection
        frame."""
        corners = self.world_corners()
        if corners is None:
            return None, None
        return corners.min(axis=0), corners.max(axis=0)

    def to_world(self, points) -> np.ndarray:
        """``(N, 3)`` points of the cloud's own frame, placed by ``xform``
        (float64)."""
        pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
        m = np.asarray(self.xform, dtype=np.float64)
        return pts @ m[:3, :3].T + m[:3, 3]

    def elevation_key(self):
        """What the elevation colours depend on beyond the points: ``None``
        while the committed placement keeps world Z ordered as local Z is
        (a move, a turn about Z, a scale up or down), else the direction
        of world "up" in the cloud's own frame. The GPU upload keys on it,
        so only a tilt or a flip of Z paints the cloud again."""
        return self._shade_row

    def settle_colours(self) -> None:
        """Take the elevation colours' "up" from ``xform`` as it is now.

        Called when a placement is COMMITTED (the transform command, an
        opened document) and not on every frame of a drag: a scan tilted
        live would otherwise rebuild its colours and upload them again on
        each mouse move. The ramp is stretched between percentiles, so a
        shift or a uniform scale of Z changes no colour; only a direction
        that mixes X or Y into world Z, or turns it over, does."""
        row = np.asarray(self.xform, dtype=np.float64)[2, :3]
        norm = float(np.linalg.norm(row))
        tilt = float(np.hypot(row[0], row[1]))
        if not np.isfinite(norm) or norm <= 0.0 or (
                tilt <= 1e-6 * abs(row[2]) and row[2] > 0.0):
            self._shade_row = None
            return
        # Rounded: a turn about Z composed in single precision leaves
        # 1e-8 crumbs in the row, which must not count as a new tilt.
        self._shade_row = tuple(round(float(v) / norm, 6) for v in row)


class PointCloud(CloudBase):
    """A point cloud held in the document, placed in the scene's local
    frame (see :class:`CloudBase` for what every cloud has).

    ``positions`` is ``(N, 3)`` float32 in local metres; ``colors`` is
    ``(N, 3)`` uint8 or ``None``; ``intensity`` is ``(N,)`` float32 in 0..1
    or ``None``."""

    def __init__(self, positions, colors=None, intensity=None, *,
                 name: str = "", source=None, offset=None,
                 total_points: int | None = None) -> None:
        super().__init__(name=name, offset=offset)
        self.positions = np.ascontiguousarray(positions, dtype=np.float32)
        self.colors = (None if colors is None
                       else np.ascontiguousarray(colors, dtype=np.uint8))
        self.intensity = (None if intensity is None
                          else np.ascontiguousarray(intensity,
                                                    dtype=np.float32))
        self.source = source            # provenance only, never resolved
        self.total_points = int(total_points if total_points is not None
                                else len(self.positions))
        self.color_mode = "rgb" if self.colors is not None else "elevation"
        #: ``(key, bytes)`` of the last packing (see :func:`_packed`).
        self._npz = None
        #: ``(key, SnapIndex)``, put in place in one assignment (see
        #: :func:`index_in_background`).
        self._snap_index = None
        #: The key of the index a thread is making now, and of the one that
        #: could not be made (no thread tries those points again).
        self._index_building = None
        self._index_failed = None
        self._box = None

    @property
    def point_count(self) -> int:
        return int(len(self.positions))

    @property
    def thinned(self) -> bool:
        return self.total_points > self.point_count

    def bounds(self):
        """``(lo, hi)`` of the points as stored — in the cloud's OWN frame,
        before ``xform`` — as NumPy ``(3,)`` arrays, or ``(None, None)``.
        Kept: a box of five million points is a full pass over them, and
        the Scale tool and the selection box ask on every frame."""
        if not self.point_count:
            return None, None
        key = (self.revision, id(self.positions))
        if self._box is None or self._box[0] != key:
            self._box = (key, (self.positions.min(axis=0),
                               self.positions.max(axis=0)))
        lo, hi = self._box[1]
        return lo.copy(), hi.copy()

    def _index_key(self) -> tuple:
        """What a snap index is good for: these very points."""
        return (self.revision, id(self.positions))

    def snap_index(self):
        """The :class:`SnapIndex` of the points, made on first use — here,
        on the calling thread; ``None`` for a cloud small enough to scan.
        The import calls it in its reading thread; the cursor asks
        :meth:`ready_snap_index` instead, which never waits for one."""
        if self.point_count < SNAP_INDEX_FROM:
            return None
        key = self._index_key()
        kept = self._snap_index
        if kept is None or kept[0] != key:
            kept = (key, SnapIndex(self.positions))
            self._snap_index = kept         # one assignment, never half made
        return kept[1]

    def ready_snap_index(self):
        """``(ready, index)``, building nothing: ``(True, None)`` for a cloud
        small enough to scan whole, ``(True, index)`` once the index of the
        points as they are now is made, ``(False, None)`` while it is not —
        a thread is making it (:func:`index_in_background`), or nobody
        has asked yet."""
        if self.point_count < SNAP_INDEX_FROM:
            return True, None
        kept = self._snap_index
        if kept is not None and kept[0] == self._index_key():
            return True, kept[1]
        return False, None

    def effective_mode(self) -> str:
        """The colour mode actually drawn: a mode the file has no data for
        falls back to elevation rather than painting the cloud one flat
        colour nobody asked for."""
        mode = self.color_mode if self.color_mode in COLOR_MODES else "rgb"
        if mode == "rgb" and self.colors is None:
            return "elevation"
        if mode == "intensity" and self.intensity is None:
            return "elevation"
        return mode

    def display_colors(self) -> np.ndarray:
        """``(N, 3)`` uint8 colours for the current mode."""
        mode = self.effective_mode()
        n = self.point_count
        if mode == "rgb":
            return self.colors
        if mode == "single":
            return np.full((n, 3), (150, 150, 150), dtype=np.uint8)
        if mode == "intensity":
            v = _stretch(self.intensity)
            g = (60 + v * 195).astype(np.uint8)
            return np.stack([g, g, g], axis=1)
        # By WORLD elevation: a scan stood up on its side is coloured by
        # what is up now, not by the axis the scanner called up.
        up = self.elevation_key()
        height = (self.positions[:, 2] if up is None
                  else self.positions @ np.asarray(up, dtype=np.float32))
        return elevation_ramp(_stretch(height))


# ---- Colour helpers ---------------------------------------------------------

#: Elevation ramp, low → high: deep blue, cyan, green, yellow, red.
_RAMP = np.array([(40, 60, 200), (40, 190, 230), (60, 200, 90),
                  (240, 220, 60), (220, 60, 40)], dtype=np.float32)


def _finite(values) -> np.ndarray:
    v = np.asarray(values, dtype=np.float32)
    if len(v) and not np.isfinite(v).all():
        v = np.nan_to_num(v, nan=0.0, posinf=0.0, neginf=0.0)
    return v


def ramp_range(values) -> tuple[float, float]:
    """The 2nd and 98th percentiles of ``values``, ``(0, 0)`` for none:
    the span a ramp is stretched over (see :func:`_stretch`)."""
    v = _finite(values)
    if not len(v):
        return 0.0, 0.0
    lo, hi = np.percentile(v, (2.0, 98.0))
    return float(lo), float(hi)


def stretch_between(values, lo: float, hi: float) -> np.ndarray:
    """``values`` mapped onto 0..1 between ``lo`` and ``hi``, clipped; all
    0 when the span is empty. A linked cloud stretches each node between
    the percentiles of the WHOLE file (``georef.copc_cloud``), so every
    node of it is coloured alike."""
    v = _finite(values)
    if not len(v) or not hi > lo:
        return np.zeros(len(v), dtype=np.float32)
    return np.clip((v - np.float32(lo)) / np.float32(hi - lo), 0.0, 1.0)


def _stretch(values) -> np.ndarray:
    """``values`` mapped onto 0..1 between their 2nd and 98th percentiles —
    a few stray points (a bird, the scanner's tripod) must not squash the
    whole ramp into one colour."""
    v = _finite(values)
    if not len(v):
        return v
    lo, hi = np.percentile(v, (2.0, 98.0))
    if not hi > lo:
        return np.zeros(len(v), dtype=np.float32)
    return np.clip((v - lo) / (hi - lo), 0.0, 1.0)


def elevation_ramp(t) -> np.ndarray:
    """``(N,)`` values in 0..1 → ``(N, 3)`` uint8 colours on :data:`_RAMP`."""
    t = np.asarray(t, dtype=np.float32) * (len(_RAMP) - 1)
    i = np.clip(t.astype(np.int64), 0, len(_RAMP) - 2)
    f = (t - i)[:, None]
    rgb = _RAMP[i] * (1.0 - f) + _RAMP[i + 1] * f
    return np.clip(rgb + 0.5, 0, 255).astype(np.uint8)


def _colors_to_u8(rgb) -> np.ndarray | None:
    """Colour channels of any integer or float width → uint8, or ``None``
    when the file carries no colour (all zero)."""
    rgb = np.asarray(rgb)
    if not len(rgb):
        return None
    if np.issubdtype(rgb.dtype, np.floating):
        rgb = np.nan_to_num(rgb, nan=0.0, posinf=0.0, neginf=0.0)
    top = float(rgb.max())
    if top <= 0:
        return None
    if np.issubdtype(rgb.dtype, np.floating):
        scale = 255.0 if top <= 1.0 else (255.0 / 65535.0 if top > 255 else 1.0)
        return np.clip(rgb * scale + 0.5, 0, 255).astype(np.uint8)
    if top > 255:
        return (rgb.astype(np.uint32) >> 8).astype(np.uint8)
    return rgb.astype(np.uint8)


def _pick(total: int, max_points: int | None) -> np.ndarray | None:
    """Sorted indices of the points to keep, or ``None`` to keep all."""
    if not max_points or total <= max_points:
        return None
    rng = np.random.default_rng(0)
    return np.sort(rng.choice(total, size=int(max_points), replace=False))


# ---- LAS --------------------------------------------------------------------

#: Byte offset of the colour channels per LAS point format (``None``: none).
_LAS_RGB_AT = {0: None, 1: None, 2: 20, 3: 28, 4: None, 5: 28,
               6: None, 7: 30, 8: 30, 9: None, 10: 30}
#: Smallest record each point format can have.
_LAS_MIN_RECORD = {0: 20, 1: 28, 2: 26, 3: 34, 4: 57, 5: 63,
                   6: 30, 7: 36, 8: 38, 9: 59, 10: 67}


def read_las(path, max_points: int | None = DEFAULT_MAX_POINTS):
    """``(xyz float64, rgb uint8|None, intensity float32|None, total)``."""
    path = Path(path)
    with open(path, "rb") as f:
        head = f.read(375)
    if len(head) < 227 or head[:4] != b"LASF":
        raise PointCloudError("Not a LAS file.")
    minor = head[25]
    data_at = struct.unpack_from("<I", head, 96)[0]
    fmt_byte = head[104]
    record = struct.unpack_from("<H", head, 105)[0]
    count = struct.unpack_from("<I", head, 107)[0]
    if minor >= 4 and len(head) >= 255:
        count14 = struct.unpack_from("<Q", head, 247)[0]
        if count14:
            count = count14
    scale = np.array(struct.unpack_from("<3d", head, 131))
    offset = np.array(struct.unpack_from("<3d", head, 155))
    if fmt_byte & 0xC0 or path.suffix.lower() == ".laz":
        raise PointCloudError(
            "Compressed LAZ files are not supported yet. Convert it to an "
            "uncompressed LAS first (for example with the free laszip or "
            "PDAL tools).")
    fmt = fmt_byte & 0x3F
    if fmt not in _LAS_RGB_AT:
        raise PointCloudError("LAS point format {fmt} is not supported.",
                              fmt=fmt)
    if record < _LAS_MIN_RECORD[fmt]:
        raise PointCloudError("The LAS file is damaged (point record too "
                              "short).")
    size = path.stat().st_size
    count = int(min(count, max(0, (size - data_at) // record)))
    if count <= 0:
        raise PointCloudError("The file has no points.")
    raw = np.memmap(path, dtype=np.uint8, mode="r", offset=data_at,
                    shape=(count, record))
    keep = _pick(count, max_points)
    rows = raw if keep is None else raw[keep]
    rows = np.ascontiguousarray(rows)
    ints = rows[:, 0:12].copy().view("<i4").reshape(-1, 3)
    xyz = ints.astype(np.float64) * scale + offset
    intensity = rows[:, 12:14].copy().view("<u2").reshape(-1)
    intensity = (intensity.astype(np.float32) / 65535.0
                 if intensity.any() else None)
    rgb = None
    at = _LAS_RGB_AT[fmt]
    if at is not None:
        rgb = _colors_to_u8(
            rows[:, at:at + 6].copy().view("<u2").reshape(-1, 3))
    del raw
    return xyz, rgb, intensity, count


# ---- PLY --------------------------------------------------------------------

_PLY_TYPES = {"char": "i1", "int8": "i1", "uchar": "u1", "uint8": "u1",
              "short": "i2", "int16": "i2", "ushort": "u2", "uint16": "u2",
              "int": "i4", "int32": "i4", "uint": "u4", "uint32": "u4",
              "float": "f4", "float32": "f4", "double": "f8",
              "float64": "f8"}
_PLY_RGB = (("red", "green", "blue"), ("r", "g", "b"),
            ("diffuse_red", "diffuse_green", "diffuse_blue"))
_PLY_INTENSITY = ("intensity", "scalar_intensity", "scalar_Intensity",
                  "reflectance")


def _ply_header(f):
    """``(format, [(element, count, [(name, type|('list', ct, it))])])``."""
    if f.readline().strip() != b"ply":
        raise PointCloudError("Not a PLY file.")
    fmt, elements = None, []
    while True:
        line = f.readline()
        if not line:
            raise PointCloudError("The PLY file is cut short.")
        words = line.decode("ascii", "replace").split()
        if not words or words[0] in ("comment", "obj_info"):
            continue
        if words[0] == "end_header":
            return fmt, elements
        if words[0] == "format":
            fmt = words[1]
        elif words[0] == "element":
            count = int(words[2])
            if count < 0:
                raise ValueError(f"element count {count}")
            elements.append((words[1], count, []))
        elif words[0] == "property" and elements:
            if words[1] == "list":
                elements[-1][2].append((words[4], ("list", words[2],
                                                   words[3])))
            else:
                elements[-1][2].append((words[2], words[1]))


def _ply_rows(f, count: int):
    """Up to ``count`` rows of a text PLY, stopping where the file ends
    (the declared count is not to be trusted); blank lines are skipped."""
    while count > 0:
        line = f.readline()
        if not line:
            return
        if line.strip():
            count -= 1
            yield line


def read_ply(path, max_points: int | None = DEFAULT_MAX_POINTS):
    """``(xyz float64, rgb uint8|None, intensity float32|None, total)``."""
    with open(path, "rb") as f:
        fmt, elements = _ply_header(f)
        vertex = next((e for e in elements if e[0] == "vertex"), None)
        if vertex is None or not vertex[1]:
            raise PointCloudError("The file has no points.")
        names = [p[0] for p in vertex[2]]
        if not all(c in names for c in "xyz"):
            raise PointCloudError("The PLY points have no x, y, z.")
        before = elements[:elements.index(vertex)]
        if fmt == "ascii":
            for _name, n, _props in before:
                for _ in _ply_rows(f, n):
                    pass
            rows = list(_ply_rows(f, vertex[1]))
            if len(rows) < vertex[1]:
                raise PointCloudError("The PLY file is cut short.")
            text = b"".join(rows)
            del rows
            table = np.loadtxt(io.BytesIO(text), dtype=np.float64, ndmin=2)
            cols = {nm: table[:, i] for i, nm in enumerate(names)
                    if i < table.shape[1]}
        elif fmt in ("binary_little_endian", "binary_big_endian"):
            end = "<" if fmt == "binary_little_endian" else ">"
            if any(isinstance(t, tuple) for _, _, ps in before
                   for _, t in ps):
                raise PointCloudError(
                    "This PLY layout is not supported: save it with only "
                    "the points (x, y, z and colour).")
            size = Path(path).stat().st_size
            skip = sum(n * sum(np.dtype(_PLY_TYPES[t]).itemsize
                               for _, t in props) for _, n, props in before)
            if f.tell() + skip > size:
                raise PointCloudError("The PLY file is cut short.")
            f.seek(skip, 1)
            if any(isinstance(t, tuple) for _, t in vertex[2]):
                raise PointCloudError(
                    "This PLY layout is not supported: save it with only "
                    "the points (x, y, z and colour).")
            dtype = np.dtype([(nm, end + _PLY_TYPES[t])
                              for nm, t in vertex[2]])
            # Before np.fromfile sets the declared size aside.
            if vertex[1] * dtype.itemsize > size - f.tell():
                raise PointCloudError("The PLY file is cut short.")
            data = np.fromfile(f, dtype=dtype, count=vertex[1])
            if len(data) < vertex[1]:
                raise PointCloudError("The PLY file is cut short.")
            cols = {nm: data[nm] for nm in names}
        else:
            raise PointCloudError("Unknown PLY format «{fmt}».", fmt=fmt)
    total = len(cols["x"])
    keep = _pick(total, max_points)

    def col(name):
        c = cols[name]
        return c if keep is None else c[keep]

    xyz = np.stack([col("x"), col("y"), col("z")], axis=1).astype(np.float64)
    rgb = None
    for trio in _PLY_RGB:
        if all(c in cols for c in trio):
            rgb = _colors_to_u8(np.stack([col(c) for c in trio], axis=1))
            break
    intensity = None
    for name in _PLY_INTENSITY:
        if name in cols:
            intensity = _stretch(col(name))
            break
    return xyz, rgb, intensity, total


# ---- Plain text: XYZ / TXT / CSV / PTS ---------------------------------------

def read_text(path, max_points: int | None = DEFAULT_MAX_POINTS):
    """``(xyz float64, rgb uint8|None, intensity float32|None, total)``.

    Columns: ``x y z``, ``x y z i``, ``x y z r g b`` or ``x y z i r g b``
    (the PTS layout), separated by spaces, tabs, commas or semicolons. A
    PTS file's leading point count and any header line are skipped."""
    with open(path, "rb") as f:
        raw = f.read()
    text = raw.decode("utf-8", "replace")
    lines = text.splitlines()
    start = 0
    while start < len(lines):
        words = _split(lines[start])
        if len(words) >= 3 and all(_is_number(w) for w in words[:3]):
            break
        start += 1
    if start >= len(lines):
        raise PointCloudError("No x y z rows found in the file.")
    first = lines[start]
    semicolon = ";" in first
    body = "\n".join(lines[start:])
    if semicolon:
        body = body.replace(",", ".").replace(";", " ")
    else:
        body = body.replace(",", " ")
    width = len(body.split("\n", 1)[0].split())
    try:
        table = np.loadtxt(io.StringIO(body), dtype=np.float64, ndmin=2,
                           usecols=range(min(width, 7)))
    except ValueError as exc:
        raise PointCloudError("A row could not be read: {error}",
                              error=str(exc)) from exc
    total = len(table)
    keep = _pick(total, max_points)
    if keep is not None:
        table = table[keep]
    xyz = table[:, :3]
    rgb = intensity = None
    w = table.shape[1]
    if w >= 7:
        intensity = _stretch(table[:, 3])
        rgb = _colors_to_u8(table[:, 4:7])
    elif w == 6:
        rgb = _colors_to_u8(table[:, 3:6])
    elif w in (4, 5):
        intensity = _stretch(table[:, 3])
    return xyz, rgb, intensity, total


def _split(line: str) -> list[str]:
    return [w for w in re.split(r"[\s,;]+", line.strip()) if w]


def _is_number(word: str) -> bool:
    try:
        float(word)
    except ValueError:
        return False
    return True


# ---- Loading and placing ----------------------------------------------------

def read_file(path, max_points: int | None = DEFAULT_MAX_POINTS):
    """Dispatch on the suffix; ``(xyz, rgb, intensity, total)``. Whatever
    is wrong with the file comes out as a :class:`PointCloudError`."""
    try:
        return _read_file(path, max_points)
    except PointCloudError:
        raise
    except Exception as exc:  # noqa: BLE001 — a damaged file can fail anywhere
        raise PointCloudError("Could not read {file}: {error}",
                              file=Path(path).name,
                              error=str(exc) or type(exc).__name__) from exc


def _read_file(path, max_points):
    suffix = Path(path).suffix.lower()
    if suffix in (".las", ".laz"):
        return read_las(path, max_points)
    if suffix == ".ply":
        return read_ply(path, max_points)
    if suffix in (".xyz", ".txt", ".csv", ".pts"):
        return read_text(path, max_points)
    if suffix == ".e57":
        raise PointCloudError(
            "E57 files are not supported yet. Export the scan as LAS, PLY "
            "or PTS from the scanner's software.")
    raise PointCloudError("«{suffix}» is not a point cloud format.",
                          suffix=suffix)


def load_point_cloud(path, max_points: int | None = DEFAULT_MAX_POINTS,
                     offset=None) -> PointCloud:
    """Read ``path`` and place it in local metres.

    ``offset``: the one another cloud of the document already uses — a
    second scan of the same survey is moved by the same amount so the two
    line up. Without one, the file decides (:func:`formats.recenter.
    survey_offset`)."""
    from formats.recenter import survey_offset

    xyz, rgb, intensity, total = read_file(path, max_points)
    # Not a number, or past anything measured: dropped (NaN compares False).
    finite = (np.abs(xyz) <= _MAX_COORD).all(axis=1)
    if not finite.all():
        xyz = xyz[finite]
        rgb = None if rgb is None else rgb[finite]
        intensity = None if intensity is None else intensity[finite]
    if not len(xyz):
        raise PointCloudError("The file has no points.")
    lo, hi = xyz.min(axis=0), xyz.max(axis=0)
    own = survey_offset(tuple(map(float, lo)), tuple(map(float, hi)))
    if offset is None or own is None:
        offset = own
    if offset is not None:
        xyz = xyz - np.asarray(offset, dtype=np.float64)
    cloud = PointCloud(xyz, rgb, intensity, name=Path(path).stem,
                       source=str(path), offset=offset, total_points=total)
    cloud.snap_index()      # here, off the UI thread, not on the first hover
    return cloud


# ---- Snapping ---------------------------------------------------------------

#: Clouds smaller than this are scanned whole: it costs a few milliseconds.
SNAP_INDEX_FROM = 200_000
#: Cells per axis of the index (32³ numbers fit a uint16, sorted by radix).
_SNAP_CELLS = 32


class SnapIndex:
    """A cloud's points sorted into cells with their boxes, so the snap only
    looks at the points of the cells under the cursor."""

    def __init__(self, positions) -> None:
        pts = np.asarray(positions, dtype=np.float32)
        # Between the 1st and 99th percentiles of a sample: a stray point
        # must not squeeze the whole scan into one cell.
        lo, hi = np.percentile(pts[::max(1, len(pts) // 20_000)], (1.0, 99.0),
                               axis=0)
        key = np.zeros(len(pts), dtype=np.uint16)
        for k in range(3):
            scale = _SNAP_CELLS / max(float(hi[k] - lo[k]), 1e-9)
            cell = np.clip((pts[:, k] - lo[k]) * scale, 0, _SNAP_CELLS - 1)
            key = key * np.uint16(_SNAP_CELLS) + cell.astype(np.uint16)
        self.order = np.argsort(key, kind="stable").astype(np.int32)
        key = key[self.order]
        self.starts = np.flatnonzero(
            np.concatenate(([True], key[1:] != key[:-1])))
        self.ends = np.append(self.starts[1:], len(pts))
        ordered = pts[self.order]
        boxes = (np.minimum.reduceat(ordered, self.starts),
                 np.maximum.reduceat(ordered, self.starts))
        self.corners = np.stack(
            [np.stack([boxes[i][:, 0], boxes[j][:, 1], boxes[k][:, 2]], axis=1)
             for i in (0, 1) for j in (0, 1) for k in (0, 1)],
            axis=1).astype(np.float64)              # (cells, 8, 3)

    def near(self, m, width, height, px, py, radius) -> np.ndarray:
        """Indices (ascending) of the points in the cells whose projected
        box comes within ``radius`` pixels of the cursor."""
        x, y, w = (self.corners @ m[r, :3] + m[r, 3] for r in (0, 1, 3))
        front = w > 1e-6
        with np.errstate(divide="ignore", invalid="ignore"):
            sx = (x / w * 0.5 + 0.5) * width
            sy = (1.0 - (y / w * 0.5 + 0.5)) * height
        r = radius + 1.0
        hit = ((sx.min(axis=1) <= px + r) & (sx.max(axis=1) >= px - r)
               & (sy.min(axis=1) <= py + r) & (sy.max(axis=1) >= py - r))
        # A cell across the eye's plane has no projected box: kept.
        hit = np.where(front.all(axis=1), hit, front.any(axis=1))
        cells = np.flatnonzero(hit)
        if not len(cells):
            return np.empty(0, dtype=np.int32)
        return np.sort(np.concatenate(
            [self.order[self.starts[c]:self.ends[c]] for c in cells]))


#: Held while a thread's index is checked against its cloud and put in
#: place, and while a thread is given a cloud to index.
_INDEX_LOCK = threading.Lock()


def index_in_background(clouds):
    """Make the snap index of each of ``clouds`` that needs one, on a thread
    of its own; returns the thread, or ``None`` when none needs it.

    The import makes the index in its reading thread (:func:`load_point_cloud`),
    but a document OPENED brings its clouds without one, and the first hover
    made it on the UI thread: a five-million-point scan held the cursor
    still for a second or more. The window calls this as the document comes
    in, and the snap leaves a cloud out (:meth:`PointCloud.ready_snap_index`)
    until its index is there, instead of waiting for it.

    The index goes in place in ONE assignment, under :data:`_INDEX_LOCK`,
    and only if the cloud still has the points it was made from (its
    ``(revision, id(positions))``): the snap sees no index or a whole one,
    and a cloud whose points changed meanwhile never gets one made for the
    old points. A cloud already being indexed for the same points is not
    given to a second thread; one whose index could not be made (memory)
    is not tried again until its points change.

    A linked cloud (``streamed``) is left out: its points come and go node
    by node, and the snap searches the nodes in memory as they are
    (``views.viewport.streamed_clouds``)."""
    jobs = []
    with _INDEX_LOCK:
        for cloud in clouds:
            if cloud.streamed or cloud.point_count < SNAP_INDEX_FROM:
                continue
            key = cloud._index_key()
            kept = cloud._snap_index
            if (kept is not None and kept[0] == key) \
                    or key in (cloud._index_building, cloud._index_failed):
                continue
            cloud._index_building = key
            jobs.append((cloud, key, cloud.positions))
    if not jobs:
        return None

    def work():
        for cloud, key, positions in jobs:
            try:
                index = SnapIndex(positions)
            except Exception:  # noqa: BLE001 — the snap goes on without it
                index = None
            with _INDEX_LOCK:
                if cloud._index_building == key:
                    cloud._index_building = None
                if cloud._index_key() != key:
                    continue                # the points changed: stale
                if index is None:
                    cloud._index_failed = key
                else:
                    cloud._snap_index = (key, index)

    # A daemon, as the pick index's warm-up (views/viewport/_support.py):
    # closing the window does not wait for it.
    thread = threading.Thread(target=work, daemon=True,
                              name="pointcloud-snap-index")
    thread.start()
    return thread


def nearest_screen_point(positions, mvp, width: float, height: float,
                         px: float, py: float, radius: float = 8.0,
                         keep=None, index: SnapIndex | None = None):
    """Index of the cloud point under the cursor, or ``None``.

    ``mvp`` is the ``(4, 4)`` row-major projection·view. Of the points
    within ``radius`` pixels, the ones nearest the eye win (the scanned
    surface in front, not the wall behind it seen through the gaps), and
    of those the one closest to the cursor. ``keep(points) → bool mask``
    drops points a section cut hides. ``index`` (the cloud's own) gives the
    same answer without looking at every point."""
    pts = np.asarray(positions, dtype=np.float32)
    m = np.asarray(mvp, dtype=np.float64)
    if index is not None:
        rows = index.near(m, width, height, px, py, radius)
        i = nearest_screen_point(pts[rows], m, width, height, px, py, radius,
                                 keep)
        return None if i is None else int(rows[i])
    if not len(pts):
        return None
    # A cheap screen box first: only rows near the cursor pay the divide.
    clip = pts @ m[:, :3].T.astype(np.float32) + m[:, 3].astype(np.float32)
    w = clip[:, 3]
    front = w > 1e-6
    with np.errstate(divide="ignore", invalid="ignore"):
        sx = (clip[:, 0] / w * 0.5 + 0.5) * width
        sy = (1.0 - (clip[:, 1] / w * 0.5 + 0.5)) * height
    near = (front & (np.abs(sx - px) <= radius)
            & (np.abs(sy - py) <= radius))
    idx = np.nonzero(near)[0]
    if not len(idx):
        return None
    d2 = (sx[idx] - px) ** 2 + (sy[idx] - py) ** 2
    inside = d2 <= radius * radius
    idx, d2 = idx[inside], d2[inside]
    if keep is not None and len(idx):
        ok = np.asarray(keep(pts[idx]), dtype=bool)
        idx, d2 = idx[ok], d2[ok]
    if not len(idx):
        return None
    depth = w[idx]
    nearest = float(depth.min())
    front_layer = depth <= nearest * 1.03 + 0.02
    idx, d2 = idx[front_layer], d2[front_layer]
    return int(idx[int(np.argmin(d2))])


def nearest_screen_point_in(arrays, mvp, width: float, height: float,
                            px: float, py: float, radius: float = 8.0,
                            planes=None):
    """``(k, i)``: point ``i`` of ``arrays[k]`` — of the points of all the
    ``arrays`` (``(N, 3)`` float32 each, one frame, as a linked cloud's
    nodes) taken TOGETHER, the one under the cursor by the rule of
    :func:`nearest_screen_point`: within ``radius`` pixels, the layer
    nearest the eye (``w <= nearest·1.03 + 0.02``), then the closest to the
    cursor, the first of equals in ``(k, i)`` order — or ``None``.

    ``mvp`` is the ``(4, 4)`` row-major projection of the arrays' frame;
    ``planes`` ``(k, 4)`` rows of that frame (:func:`local_planes`): a point
    is kept where ``n·p + d >= -1e-6`` on every one, as
    :func:`kept_by_planes` keeps it.

    Worked in float64, one operation at a time in a fixed order, so that
    the Rust kernel (``ingetrazo_core.cloud_nearest_px``, used when the
    engine is on) gives the very same answer bit for bit — and does in a
    few tenths of a millisecond what takes NumPy some 25 ns a point."""
    m = np.asarray(mvp, dtype=np.float64).reshape(4, 4)
    rows = None
    if planes is not None:
        rows = np.asarray(planes, dtype=np.float64).reshape(-1, 4)
        if not len(rows):
            rows = None
    r = float(radius)
    kernel = _cloud_kernel()
    if kernel is not None:
        got = kernel([np.ascontiguousarray(a, dtype=np.float32)
                      for a in arrays], m.reshape(16).tolist(), float(width),
                     float(height), float(px), float(py), r,
                     None if rows is None else np.ascontiguousarray(rows))
        return None if got is None else (int(got[0]), int(got[1]))
    depth, dist, owner, index = [], [], [], []
    for k, pts in enumerate(arrays):
        p = np.asarray(pts, dtype=np.float32).reshape(-1, 3)
        if not len(p):
            continue
        # A point not finite (inf·0, inf/inf…) gives NaN, which every test
        # below leaves out — as the kernel does, without a word.
        with np.errstate(all="ignore"):
            x = p[:, 0].astype(np.float64)
            y = p[:, 1].astype(np.float64)
            z = p[:, 2].astype(np.float64)
            cw = x * m[3, 0] + y * m[3, 1] + z * m[3, 2] + m[3, 3]
            cx = x * m[0, 0] + y * m[0, 1] + z * m[0, 2] + m[0, 3]
            cy = x * m[1, 0] + y * m[1, 1] + z * m[1, 2] + m[1, 3]
            dx = (cx / cw * 0.5 + 0.5) * width - px
            dy = (1.0 - (cy / cw * 0.5 + 0.5)) * height - py
            idx = np.flatnonzero((cw > 1e-6) & (np.abs(dx) <= r)
                                 & (np.abs(dy) <= r))
            if not len(idx):
                continue
            d2 = dx[idx] * dx[idx] + dy[idx] * dy[idx]
            keep = d2 <= r * r
            if rows is not None:
                for a, b, c, d in rows:
                    keep &= (x[idx] * a + y[idx] * b + z[idx] * c
                             + d) >= -1e-6
        idx, d2 = idx[keep], d2[keep]
        if len(idx):
            depth.append(cw[idx])
            dist.append(d2)
            owner.append(np.full(len(idx), k, dtype=np.int64))
            index.append(idx)
    if not depth:
        return None
    depth = np.concatenate(depth)
    dist = np.concatenate(dist)
    nearest = depth.min()
    front = np.flatnonzero(depth <= nearest * 1.03 + 0.02)
    j = front[int(np.argmin(dist[front]))]
    return int(np.concatenate(owner)[j]), int(np.concatenate(index)[j])


def _cloud_kernel():
    """The Rust engine's :func:`nearest_screen_point_in`, when the engine
    is on and has it, else ``None``."""
    from core import _native
    return getattr(_native.native, "cloud_nearest_px", None)


# ---- The section cut, in the cloud's own frame -----------------------------

def local_planes(planes, xform=None) -> np.ndarray:
    """Cut planes given in the world, as the same planes in a cloud's own
    frame: ``(k, 4)`` float64 rows ``(n, d)`` whose KEPT side is where
    ``n·p + d >= 0`` — the contract of ``points.vert`` and ``basic.vert``.

    A world plane ``P`` meets the placed point ``M·p`` where ``P·(M·p) =
    (Mᵀ·P)·p``: the row ``P @ M`` tested against the stored point gives
    the very same number, the signed distance in WORLD metres. So the
    points are never moved to be cut, the shader keeps its one matrix,
    and the drawing and the snap, which both take their planes from
    here, cannot disagree about which points the cut hides."""
    rows = np.asarray(planes, dtype=np.float64).reshape(-1, 4)
    if xform is None or not len(rows):
        return rows
    m = np.asarray(xform, dtype=np.float64)
    if np.array_equal(m, _IDENTITY):
        return rows
    return rows @ m


def kept_by_planes(points, planes, tol: float = 1e-6) -> np.ndarray:
    """``(N,)`` bool: the points (rows of ``points``) on the kept side of
    every plane of ``planes`` (:func:`local_planes` rows, in the points'
    frame), ``tol`` metres of grace — what the section cut still shows."""
    pts = np.asarray(points, dtype=np.float64).reshape(-1, 3)
    rows = np.asarray(planes, dtype=np.float64).reshape(-1, 4)
    if not len(rows):
        return np.ones(len(pts), dtype=bool)
    side = pts @ rows[:, :3].T + rows[:, 3]
    return (side >= -tol).all(axis=1)


# ---- Storing in the document ------------------------------------------------

def _pack_key(cloud) -> tuple:
    # Not the placement: moving a cloud must never compress its points
    # again (seconds for a scanner station) — ``xform`` travels in the
    # JSON metadata, beside the arrays, not in them.
    return (cloud.revision, id(cloud.positions), id(cloud.colors),
            id(cloud.intensity))


def _stored_xform(cloud) -> list:
    """``xform`` as the document stores it: 16 numbers in COLUMN-major
    order — the order a group's placement is stored in (``QMatrix4x4.
    data()``), so the two read alike in the JSON."""
    return [float(v) for v in np.asarray(cloud.xform, np.float64).ravel(
        order="F")]


def _read_xform(raw):
    """The stored placement back as a ``(4, 4)`` matrix, or the identity
    when it is not one: 16 finite numbers, an affine bottom row
    ``0 0 0 1`` and a determinant that is not zero (a flattened cloud has
    no way back). A damaged placement puts the cloud where its file put
    it, it never drops the points."""
    try:
        if raw is None or len(raw) != 16:
            return _IDENTITY.copy()
        m = np.array([float(v) for v in raw], dtype=np.float64).reshape(
            4, 4, order="F")
    except (TypeError, ValueError):
        return _IDENTITY.copy()
    if not np.isfinite(m).all() or not np.allclose(m[3], (0, 0, 0, 1)):
        return _IDENTITY.copy()
    det = float(np.linalg.det(m[:3, :3]))
    if not np.isfinite(det) or abs(det) <= 1e-18:
        return _IDENTITY.copy()
    m[3] = (0.0, 0.0, 0.0, 1.0)
    return m


def _packed(cloud, arrays: dict) -> bytes:
    """``arrays`` as the bytes of an ``.npz``, kept on the cloud: compressing
    five million points takes seconds, and no save between two changes of
    the points needs it again."""
    kept = cloud._npz
    if kept is not None and kept[0] == _pack_key(cloud):
        return kept[1]
    buffer = io.BytesIO()
    np.savez_compressed(buffer, **arrays)
    raw = buffer.getvalue()
    cloud._npz = (_pack_key(cloud), raw)
    return raw


def display_entry(cloud) -> dict:
    """How ``cloud`` is shown and placed, as its document entry stores it —
    the same keys for both kinds of cloud."""
    entry = {"name": cloud.name, "visible": bool(cloud.visible),
             "layer": cloud.layer, "color_mode": cloud.color_mode,
             "point_size": float(cloud.point_size)}
    if cloud.offset is not None:
        entry["offset"] = list(cloud.offset)
    # Only a placement that differs from the cloud as imported: a
    # document whose clouds nobody moved is written as before.
    if cloud.transformed:
        entry["xform"] = _stored_xform(cloud)
    return entry


def apply_display(cloud, entry: dict) -> None:
    """:func:`display_entry` read back onto ``cloud``; what is missing or
    damaged keeps the cloud's default."""
    cloud.visible = bool(entry.get("visible", True))
    # A document from before clouds could move has no placement: its
    # clouds open where they were, as they always were.
    cloud.xform = _read_xform(entry.get("xform"))
    cloud.settle_colours()
    layer = entry.get("layer")
    cloud.layer = layer if isinstance(layer, str) else None
    mode = entry.get("color_mode")
    if mode in COLOR_MODES:
        cloud.color_mode = mode
    try:
        cloud.point_size = min(12.0, max(1.0, float(
            entry.get("point_size", 2.0))))
    except (TypeError, ValueError):
        pass


def read_offset(entry: dict):
    """The entry's survey offset: ``None`` when it has none, ``False`` when
    the one it has is damaged (the cloud cannot be placed)."""
    offset = entry.get("offset")
    if offset is None:
        return None
    try:
        if len(offset) == 3 and np.isfinite(
                np.asarray(offset, dtype=np.float64)).all():
            return tuple(float(v) for v in offset)
    except (TypeError, ValueError):
        pass
    return False


def source_name(source) -> str | None:
    """The name of the file a cloud was imported from, with no folder —
    what a document stores and Entity Info shows: where the file stood on
    the author's disk does not travel with the document. ``None`` when
    there is none (a document from before it was kept, or a damaged
    entry)."""
    if isinstance(source, PurePath):
        source = str(source)
    if not isinstance(source, str) or not source:
        return None
    return re.split(r"[\\/]", source)[-1] or None


def pack_clouds(clouds, doc_dir=None) -> tuple[list, dict]:
    """``(json_metadata, blobs)`` for storing ``clouds`` in an ``.igz``.

    A linked cloud is stored as its link (``georef.copc_cloud``), its
    path relative to ``doc_dir`` — the folder of the document being
    written, ``None`` when it has none — beside the absolute one."""
    meta, blobs = [], {}
    for i, cloud in enumerate(clouds):
        if cloud.streamed:
            meta.append(cloud.link_entry(doc_dir))
            continue
        if not cloud.point_count:
            continue
        member = ENTRY.format(i)
        arrays = {"positions": cloud.positions}
        if cloud.colors is not None:
            arrays["colors"] = cloud.colors
        if cloud.intensity is not None:
            arrays["intensity"] = cloud.intensity
        blobs[member] = _packed(cloud, arrays)
        entry = {"data": member, "name": cloud.name,
                 "visible": bool(cloud.visible), "layer": cloud.layer,
                 "color_mode": cloud.color_mode,
                 "point_size": float(cloud.point_size),
                 "total_points": int(cloud.total_points)}
        if cloud.offset is not None:
            entry["offset"] = list(cloud.offset)
        # Only a placement that differs from the cloud as imported: a
        # document whose clouds nobody moved is written as before.
        if cloud.transformed:
            entry["xform"] = _stored_xform(cloud)
        # The file's name alone (see :func:`source_name`).
        source = source_name(cloud.source)
        if source:
            entry["source"] = source
        meta.append(entry)
    return meta, blobs


def unpack_clouds(meta, read_blob, doc_dir=None) -> list:
    """Rebuild the stored clouds from ``meta`` plus ``read_blob(member)``.

    A damaged block is left out, never a reason to refuse the document.

    A linked cloud (``"kind": "copc"``) comes back as its link, not yet
    looked for: nothing here touches its file (this also runs for the
    temporary scenes of Insert and Paste). ``doc_dir`` is the folder its
    relative path is read against — the document's, or the one the
    document was saved from when what is read is its auto-saved copy; the
    window finds the files afterwards, off the UI thread
    (``georef.copc_loader``). A build from before linked clouds finds no
    ``data`` in such an entry and leaves it out."""
    clouds = []
    for entry in meta if isinstance(meta, list) else ():
        if isinstance(entry, dict) and entry.get("kind") == "copc":
            from georef.copc_cloud import from_entry
            cloud = from_entry(entry, doc_dir)
            if cloud is not None:
                clouds.append(cloud)
            continue
        try:
            raw = read_blob(entry.get("data", ""))
            if not raw:
                continue
            with np.load(io.BytesIO(raw)) as data:
                stored = set(data.files)
                positions = data["positions"]
                colors = data["colors"] if "colors" in data else None
                intensity = (data["intensity"] if "intensity" in data
                             else None)
            if (positions.ndim != 2 or positions.shape[1] != 3
                    or not np.isfinite(positions).all()):
                continue
            # Colours or intensities that do not match the points are left
            # out; the points themselves are still good.
            n = len(positions)
            if colors is not None and colors.shape != (n, 3):
                colors = None
            if intensity is not None and (
                    intensity.shape != (n,)
                    or not np.isfinite(intensity).all()):
                intensity = None
            offset = entry.get("offset")
            if offset is not None and not (
                    len(offset) == 3 and np.isfinite(offset).all()):
                continue
            # A document from before #1588 kept the whole path: its name
            # alone from here on, as a save writes it.
            cloud = PointCloud(positions, colors, intensity,
                               name=str(entry.get("name", "")),
                               source=source_name(entry.get("source")),
                               offset=offset,
                               total_points=entry.get("total_points"))
        except Exception:  # noqa: BLE001 — a broken block is not a broken document
            continue
        apply_display(cloud, entry)
        kept = {"positions": True, "colors": colors is not None,
                "intensity": intensity is not None}
        if stored == {k for k, v in kept.items() if v}:
            cloud._npz = (_pack_key(cloud), raw)    # saved again as it came
        clouds.append(cloud)
    return clouds
