# SPDX-License-Identifier: GPL-3.0-or-later
# Copyright (C) 2026 Marco Sumari Tellez and IngeTrazo contributors.
"""Parity of the two .skp readers: OpenSKP in Python vs its Rust port
(``formats.skp_rust``), one file at a time.

For each file, both readers parse it and the import adapts each model
(``formats.skp_openskp._adapt``). Compared, field by field:

* the raw models: every definition's vertices, edges, faces (loops, tags,
  materials, UVs, hidden/soft/smooth), instances (matrix, tag, hidden,
  group/component, dynamic attributes), texts, dimensions, guides, arcs;
  the model's tags (with their folders), materials and textures, scenes,
  camera, styles and its own attribute dictionaries;
* the import payloads (groups, prototypes, faces, edges, materials,
  dimensions, texts) — equal payloads build equal scenes.

Each file runs in its own process (``--one``), so a huge model's memory is
returned before the next. Prints one JSON line per file.

Usage::

    python scripts/skp_rust_parity.py LIST.txt [--out results.jsonl] [--timeout 1800]
"""
from __future__ import annotations

import gc
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))


# ---- canonical digests ---------------------------------------------------------

def _canon(o):
    """A comparable, repr-stable form of a model value."""
    if o is None or isinstance(o, (bool, str)):
        return o
    if isinstance(o, int):
        return int(o)
    if isinstance(o, float):
        return float(o)
    if isinstance(o, bytes):
        return ("bytes", len(o), hashlib.blake2b(o, digest_size=8).hexdigest())
    if isinstance(o, (list, tuple)):
        return tuple(_canon(x) for x in o)
    if isinstance(o, dict):
        return tuple(sorted((repr(k), _canon(v)) for k, v in o.items()))
    if hasattr(o, "__dict__"):
        return (type(o).__name__,) + tuple(
            (k, _canon(v)) for k, v in sorted(vars(o).items())
            if not k.startswith("_"))
    return repr(o)


def _h(o) -> int:
    return hash(repr(_canon(o)))


_COLLECTIONS = ("vertices", "edges", "faces", "arcs")
_LISTS = ("instances", "texts", "dimensions", "section_planes",
          "construction_lines", "construction_points")


def model_digest(model) -> dict:
    """``{key: digest}`` for every comparable part of ``model``; element
    collections are digested per element and attribute so a difference
    says where it is."""
    out = {}
    defs = dict(getattr(model, "definitions", {}) or {})
    defs["ROOT"] = model.root
    for did, d in defs.items():
        tag = f"def[{did}:{getattr(d, 'name', '')}]"
        for name, value in sorted(vars(d).items()):
            if name.startswith("_"):
                continue
            if name in _COLLECTIONS:
                out[f"{tag}.{name}#count"] = len(value)
                attrs = set()
                for e in value.values():
                    attrs.update(k for k in vars(e) if not k.startswith("_"))
                for a in sorted(attrs):
                    out[f"{tag}.{name}.{a}"] = {
                        k: _h(getattr(e, a, "<missing>"))
                        for k, e in value.items()}
            elif name in _LISTS:
                out[f"{tag}.{name}#count"] = len(value)
                attrs = set()
                for e in value:
                    attrs.update(k for k in vars(e) if not k.startswith("_"))
                for a in sorted(attrs):
                    out[f"{tag}.{name}.{a}"] = {
                        i: _h(getattr(e, a, "<missing>"))
                        for i, e in enumerate(value)}
            else:
                out[f"{tag}.{name}"] = _h(value)
    for name, value in sorted(vars(model).items()):
        if name.startswith("_") or name in ("definitions", "root"):
            continue
        if name == "materials_by_id":
            out["model.materials_by_id"] = {
                k: _h(getattr(v, "name", None)) for k, v in value.items()}
        elif isinstance(value, list):
            out[f"model.{name}#count"] = len(value)
            out[f"model.{name}"] = {i: _h(v) for i, v in enumerate(value)}
        else:
            out[f"model.{name}"] = _h(value)
    return out


class _PayloadHasher:
    def __init__(self):
        self.h = hashlib.blake2b(digest_size=16)

    def feed(self, o):
        import numpy as np
        h = self.h
        if o is None or isinstance(o, (bool, int, float, str)):
            h.update(repr(o).encode())
        elif isinstance(o, np.ndarray):
            h.update(repr((o.dtype.str, o.shape)).encode())
            h.update(np.ascontiguousarray(o).tobytes())
        elif hasattr(o, "_array") and hasattr(o, "_indices"):      # PointRows
            a = np.asarray(o._array)[list(o._indices)]
            self.feed(a)
        elif hasattr(o, "chunks"):                                  # SoftSegments
            for c in o.chunks:
                self.feed(np.asarray(c))
        elif isinstance(o, dict):
            h.update(b"{")
            for k in sorted(o, key=repr):
                if k == "_consume_geometry":
                    continue
                h.update(repr(k).encode())
                self.feed(o[k])
            h.update(b"}")
        elif isinstance(o, (list, tuple, set, frozenset)):
            h.update(b"[")
            items = sorted(o, key=repr) if isinstance(o, (set, frozenset)) else o
            for x in items:
                self.feed(x)
            h.update(b"]")
        elif type(o).__name__ == "QMatrix4x4":
            h.update(repr(o.data()).encode())
        elif type(o).__name__ == "QVector3D":
            h.update(repr((o.x(), o.y(), o.z())).encode())
        else:
            h.update(repr(o).encode())

    def digest(self):
        return self.h.hexdigest()


def _hd(o) -> str:
    hs = _PayloadHasher()
    hs.feed(o)
    return hs.digest()


def _part_unordered(part) -> str:
    """A group or prototype's digest that ignores the ORDER of its faces and
    edges (the Rust port keeps a definition's entities sorted by id, the
    Python one in file order) but not their content."""
    import numpy as np
    keys = {}
    for k, v in part.items():
        if k == "faces":
            keys[k] = sorted(_hd(f) for f in v or ())
        elif k == "soft_edges" and v is not None:
            segs = [np.asarray(c).reshape(-1, 6) for c in getattr(v, "chunks", ())]
            rows = np.concatenate(segs) if segs else np.zeros((0, 6), np.float32)
            keys[k] = sorted(r.tobytes().hex() for r in rows)
        elif k == "loose_edges":
            keys[k] = sorted(_hd(e) for e in v or ())
        elif k == "children":
            keys[k] = sorted(_part_unordered(c) if isinstance(c, dict) else _hd(c)
                             for c in v or ())
        else:
            keys[k] = _hd(v)
    return _hd(keys)


def payload_digest(payload) -> dict:
    out = {}
    if not payload:
        return {"payload": None}
    for k in sorted(payload):
        if k.startswith("_"):
            continue
        out[k] = _hd(payload[k])
        if k in ("groups", "protos"):
            # Same parts with the same content, whatever their order and
            # the order of the faces inside them.
            out[f"~{k}"] = _hd(sorted(_part_unordered(p) for p in payload[k]))

    def count(parts):
        faces = edges = 0
        for p in parts or ():
            faces += len(p.get("faces") or ())
            edges += len(p.get("loose_edges") or ())
            se = p.get("soft_edges")
            edges += len(se) if se is not None else 0
        return faces, edges
    gf, ge = count(payload.get("groups"))
    pf, pe = count(payload.get("protos"))
    out["#groups"] = len(payload.get("groups") or ())
    out["#protos"] = len(payload.get("protos") or ())
    out["#faces"] = gf + pf
    out["#edges"] = ge + pe
    out["#materials"] = len(payload.get("materials") or ())
    out["#dimensions"] = len(payload.get("dimensions") or ())
    out["#texts"] = len(payload.get("texts") or ())
    return out


def _compare(a: dict, b: dict, limit=40) -> list:
    diffs = []
    for k in sorted(set(a) | set(b), key=str):
        va, vb = a.get(k, "<absent>"), b.get(k, "<absent>")
        if va == vb:
            continue
        if isinstance(va, dict) and isinstance(vb, dict):
            only_a = [x for x in va if x not in vb]
            only_b = [x for x in vb if x not in va]
            differ = [x for x in va if x in vb and va[x] != vb[x]]
            diffs.append(f"{k}: {len(differ)} differ, {len(only_a)} only Python, "
                         f"{len(only_b)} only Rust (e.g. {(differ or only_a or only_b)[:3]})")
        else:
            diffs.append(f"{k}: python={va!r} rust={vb!r}"[:300])
        if len(diffs) >= limit:
            diffs.append("…")
            break
    return diffs


# ---- one file ------------------------------------------------------------------

def run_one(path: str) -> dict:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    import resource
    import openskp
    from formats import openskp_compat, skp_openskp, skp_rust

    rec = {"file": path, "MB": round(os.path.getsize(path) / 1e6, 2)}
    openskp_compat.apply()

    def side(label, parse):
        gc.collect()
        openskp_compat.reset_group_definitions()
        t = time.perf_counter()
        try:
            model = parse()
        except Exception as exc:  # noqa: BLE001
            rec[f"{label}_error"] = f"{type(exc).__name__}: {exc}"[:300]
            return None, None
        rec[f"{label}_parse_s"] = round(time.perf_counter() - t, 3)
        if model is None:
            rec[f"{label}_error"] = "fallback (None)"
            return None, None
        t = time.perf_counter()
        md = model_digest(model)
        rec[f"{label}_digest_s"] = round(time.perf_counter() - t, 3)
        t = time.perf_counter()
        try:
            payload = skp_openskp._adapt(model, Path(path).stem, skp_path=path,
                                         consume=True)
        except Exception as exc:  # noqa: BLE001
            rec[f"{label}_adapt_error"] = f"{type(exc).__name__}: {exc}"[:300]
            payload = None
        rec[f"{label}_adapt_s"] = round(time.perf_counter() - t, 3)
        del model
        pd = payload_digest(payload)
        del payload
        gc.collect()
        return md, pd

    os.environ["INGETRAZO_SKP_RUST"] = "1"
    os.environ.setdefault("INGETRAZO_RUST", "1")
    md_r, pd_r = side("rust", lambda: skp_rust.parse_model(openskp_compat, path))
    md_p, pd_p = side("python", lambda: skp_openskp._parse_raw(
        openskp, openskp_compat, path))
    rec["maxrss_MB"] = round(resource.getrusage(resource.RUSAGE_SELF).ru_maxrss / 1024)
    if md_p is None or md_r is None:
        rec["status"] = "python-failed" if md_p is None and md_r is not None else \
            "rust-failed" if md_r is None and md_p is not None else "both-failed"
        if pd_p:
            rec["python_counts"] = {k: v for k, v in pd_p.items() if k.startswith("#")}
        return rec
    rec["model_diffs"] = _compare(md_p, md_r)
    rec["payload_diffs"] = _compare(pd_p, pd_r)
    # Differences that are only the order of entities (see _part_unordered).
    strict = [k for k in ("groups", "protos") if pd_p.get(k) != pd_r.get(k)]
    rec["order_only"] = bool(strict) and all(
        pd_p.get("~" + k) == pd_r.get("~" + k) for k in strict)
    rec["counts"] = {k: v for k, v in pd_p.items() if k.startswith("#")}
    unordered = [d for d in rec["payload_diffs"]
                 if not d.startswith(("groups:", "protos:"))]
    rec["status"] = "same" if not rec["model_diffs"] and not rec["payload_diffs"] \
        else "payload-same" if not rec["payload_diffs"] \
        else "same-but-order" if rec["order_only"] and not unordered \
        else "different"
    return rec


def main(argv=None) -> int:
    import argparse
    ap = argparse.ArgumentParser()
    ap.add_argument("list", nargs="?")
    ap.add_argument("--one")
    ap.add_argument("--out")
    ap.add_argument("--timeout", type=int, default=1800)
    args = ap.parse_args(argv)
    if args.one:
        print("RESULT " + json.dumps(run_one(args.one), ensure_ascii=False))
        return 0
    files = [ln.strip() for ln in Path(args.list).read_text().splitlines()
             if ln.strip()]
    out = open(args.out, "a", encoding="utf8") if args.out else None
    for f in files:
        if not os.path.isfile(f):
            rec = {"file": f, "status": "missing"}
        else:
            try:
                p = subprocess.run([sys.executable, __file__, "--one", f],
                                   capture_output=True, text=True,
                                   timeout=args.timeout)
                line = next((ln for ln in p.stdout.splitlines()
                             if ln.startswith("RESULT ")), None)
                rec = json.loads(line[7:]) if line else {
                    "file": f, "status": "crashed", "rc": p.returncode,
                    "stderr": p.stderr[-800:]}
            except subprocess.TimeoutExpired:
                rec = {"file": f, "status": "timeout"}
        s = json.dumps(rec, ensure_ascii=False)
        print(s, flush=True)
        if out:
            out.write(s + "\n")
            out.flush()
    return 0


if __name__ == "__main__":
    sys.exit(main())
