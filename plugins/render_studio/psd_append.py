"""Put one more layer on top of a PSD that Render Studio's Blender script wrote (``studio_scene.write_psd``: 16 bits, RGB, the layers in an
``Lr16`` block, the merged picture raw), without Blender: the outlines, which the window draws (and restyles) after the render, go in
this way as a Normal layer with its own transparency over the layers of light. NumPy and zlib only."""
from __future__ import annotations

import struct
import zlib

import numpy as np


def _channel(plane: np.ndarray) -> bytes:
    """One 16-bit channel: ZIP with prediction (each row as the difference from the one before it in the row)."""
    q = plane.astype(np.int64)
    d = (np.diff(q, axis=1, prepend=0) & 0xFFFF).astype(">u2")
    return (3).to_bytes(2, "big") + zlib.compress(d.tobytes(), 6)


def _name_blocks(name: str) -> tuple:
    short = name.encode("latin-1", "replace")[:255]
    pascal = bytes([len(short)]) + short
    pascal += b"\0" * (-len(pascal) % 4)
    uni = name.encode("utf-16-be")
    size = 4 + len(uni)
    luni = b"8BIM" + b"luni" + struct.pack(">I", (size + 3) & ~3) + struct.pack(">I", len(name)) + uni + b"\0" * (-size % 4)
    return pascal, luni


def add_layer(path, name: str, rgba, visible: bool = True) -> bool:
    """Add ``rgba`` (H×W×4 uint8, straight alpha, the size of the PSD) as the top layer ``name``; when ``visible`` the merged picture gets
    it over it too. False (the file untouched) when the file is not one Render Studio wrote or does not fit. Never raises."""
    try:
        with open(path, "rb") as f:
            raw = f.read()
        rgba = np.asarray(rgba)
        if raw[:4] != b"8BPS" or rgba.ndim != 3 or rgba.shape[2] != 4:
            return False
        channels, H, W, depth, mode = struct.unpack(">HIIHH", raw[12:26])
        if depth != 16 or mode != 3 or rgba.shape[:2] != (H, W):
            return False
        pos = 26
        n = struct.unpack(">I", raw[pos:pos + 4])[0]
        pos += 4 + n                                              # colour mode data
        n = struct.unpack(">I", raw[pos:pos + 4])[0]
        pos += 4 + n                                              # image resources
        head_end = pos
        slen = struct.unpack(">I", raw[pos:pos + 4])[0]
        sec = raw[pos + 4:pos + 4 + slen]
        tail = pos + 4 + slen                                     # where the merged picture starts
        if len(sec) < 20 or sec[:8] != b"\0" * 8 or sec[8:16] != b"8BIMLr16":
            return False
        blen = struct.unpack(">I", sec[16:20])[0]
        body = sec[20:20 + blen]
        if 20 + blen != len(sec) and sec[20 + blen:] != b"\0" * (len(sec) - 20 - blen):
            return False                                          # another block after it: not ours
        count = struct.unpack(">h", body[:2])[0]
        k = abs(count)
        p = 2
        data_len = 0
        for _ in range(k):
            nch = struct.unpack(">H", body[p + 16:p + 18])[0]
            p += 18
            for _c in range(nch):
                data_len += struct.unpack(">I", body[p + 2:p + 6])[0]
                p += 6
            p += 12
            extra = struct.unpack(">I", body[p:p + 4])[0]
            p += 4 + extra
        recs_end = p
        datas = body[recs_end:recs_end + data_len]
        if len(datas) != data_len:
            return False
        r16 = (rgba.astype(np.uint16) * 257)
        planes = [(-1, r16[..., 3]), (0, r16[..., 0]), (1, r16[..., 1]), (2, r16[..., 2])]
        blobs = [(cid, _channel(pl)) for cid, pl in planes]
        pascal, luni = _name_blocks(name)
        rec = struct.pack(">iiii", 0, 0, H, W) + struct.pack(">H", len(blobs))
        for cid, blob in blobs:
            rec += struct.pack(">hI", cid, len(blob))
        extra = struct.pack(">I", 0) + struct.pack(">I", 0) + pascal + luni
        rec += b"8BIM" + b"norm" + struct.pack(">BBBB", 255, 0, 0 if visible else 2, 0) + struct.pack(">I", len(extra)) + extra
        new_count = (-(k + 1)) if count < 0 else (k + 1)
        nbody = struct.pack(">h", new_count) + body[2:recs_end] + rec + datas + b"".join(b for _c, b in blobs)
        nbody += b"\0" * (-len(nbody) % 4)
        nsec = b"\0" * 8 + b"8BIM" + b"Lr16" + struct.pack(">I", len(nbody)) + nbody
        merged = bytearray(raw[tail:])
        if visible and len(merged) >= 2 + channels * H * W * 2 and struct.unpack(">H", bytes(merged[:2]))[0] == 0:
            m = np.frombuffer(bytes(merged[2:2 + channels * H * W * 2]), dtype=">u2").reshape(channels, H, W).astype(np.float64)
            a = r16[..., 3].astype(np.float64) / 65535.0
            for c in range(3):
                m[c] = r16[..., c] * a + m[c] * (1.0 - a)
            if channels == 4:
                m[3] = 65535.0 * a + m[3] * (1.0 - a)
            merged[2:2 + channels * H * W * 2] = np.rint(np.clip(m, 0, 65535)).astype(">u2").tobytes()
        out = raw[:head_end] + struct.pack(">I", len(nsec)) + nsec + bytes(merged)
        with open(path, "wb") as f:
            f.write(out)
        return True
    except Exception:  # noqa: BLE001 - the PSD stays as it was
        return False
