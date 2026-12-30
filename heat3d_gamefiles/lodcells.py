"""
Level detail steps for a baked level.

Many extractors write a level as one baked mesh: every placed model melted into
the level's triangles, the game's own levels of detail gone. The viewer then has
one shape for it, and its **Level detail** setting (Full, Auto, Simplified) has
nothing to choose from. This post-step gives such a level real steps without
touching what it draws at Full:

- its structures (nodes labelled ``structure:``) are cut into cells of the map,
  about ``cell_triangles`` triangles each, by the triangles' centres;
- each cell becomes one placed kind (an ``EXT_mesh_gpu_instancing`` node with one
  instance, ``extras.drawAs = "structure"``): its finest shape is the cell's own
  triangles exactly as baked (same corners, same normals, UVs, colours and
  materials; only moved by the instance's translation, chosen so that adding it
  back gives every corner's float bits again), then two or three simplified
  shapes (``extras.lods``), each about a quarter of the one before;
- ``extras.lodDistances`` says how far each shape is drawn: where the next
  coarser shape's error (how far a corner moved off the finer surface) is under
  ``tolerance_px`` pixels on the viewer's reference view (1080 pixels high,
  60 degrees);
- ``extras.lodSource = "simplified"`` tells the viewer the coarser shapes are
  ours, not the game's: Full draws the finest shape everywhere, so Full stays
  the level as it was, triangle for triangle.

The simplification clusters the cell's corners, welded by position, on a grid
(the grid size searched so a step keeps about a quarter of the triangles of the
one before) and moves each corner onto the corner of its grid box nearest the
box's middle: no corner moves further than one box, so a step's error is known
and its distance follows from it. A seam between two texture islands or two
materials does not open, since both sides move onto the same welded corner; and
since every corner lands on one that exists, it keeps its own UV, normal and
colour, the UV of the same material at that spot where it crossed a seam.
Quadric edge collapse (tried first) moved the outlines of the open pieces game
levels are made of (72 % of a Counter-Strike cell's corners lie on an open
edge) by metres at a quarter of the triangles.

An object a replay can break (a node named ``... breakable <id>``) stays one in
its cell: its corners carry its number (``_BREAKABLE``, counted from 1 in the
cell's ``extras.breakables``), in every shape, so a struck wall leaves the level.

Ground, water, navigation meshes, the game's own placed kinds, helpers the viewer
never draws, and anything with attributes the placed-kind path does not draw
(layer weights, morph targets, skins) are left exactly as they are.
"""

from __future__ import annotations

import json
import math
import os
import re
import struct
import time
from pathlib import Path

import numpy as np

#: Bump when the written cells change; kept in ``asset.extras.lodSteps``.
LOD_STEPS_VERSION = 1

#: The viewer's reference view for ``lodDistances`` (plants.ts LOD_REF_FOCAL_PX): 1080 pixels, 60 degrees high.
REF_FOCAL_PX = 540.0 / math.tan(math.pi / 6)

#: Node names the viewer reads as structures (classify.ts: the exporter's label).
_ROLE = re.compile(r"^\s*([A-Za-z]+)\s*[:|]")
#: A part a replay can break, by its node's name (breakables.ts); in a cell its corners say which (`_BREAKABLE`).
_BREAKABLE = re.compile(r" breakable (\d+)$")
#: Helpers the viewer never draws (modelParse.ts HELPER_MESH).
_HELPER = re.compile(r"(collision|audioblocker|occluder)", re.I)
#: Attributes a placed kind's shape carries; anything else keeps its node baked.
_ATTRS = re.compile(r"^(POSITION|NORMAL|TANGENT|TEXCOORD_\d+|COLOR_\d+)$")

_DTYPE = {5120: np.int8, 5121: np.uint8, 5122: np.int16, 5123: np.uint16, 5125: np.uint32, 5126: np.float32}
_COMPS = {"SCALAR": 1, "VEC2": 2, "VEC3": 3, "VEC4": 4, "MAT2": 4, "MAT3": 9, "MAT4": 16}
_NORM = {5120: 127.0, 5121: 255.0, 5122: 32767.0, 5123: 65535.0}
_CTYPE = {np.dtype(v): k for k, v in _DTYPE.items()}
_TYPE = {1: "SCALAR", 2: "VEC2", 3: "VEC3", 4: "VEC4"}


# ---------------------------------------------------------------- reading ----


def read_glb(path: Path) -> tuple[dict, memoryview]:
    """A .glb's JSON and its binary chunk (empty when it has none)."""
    raw = Path(path).read_bytes()
    magic, version, total = struct.unpack_from("<III", raw, 0)
    if magic != 0x46546C67 or version != 2:
        raise ValueError(f"{path}: not a glTF 2.0 binary")
    jl, jt = struct.unpack_from("<II", raw, 12)
    if jt != 0x4E4F534A:
        raise ValueError(f"{path}: first chunk is not JSON")
    doc = json.loads(raw[20 : 20 + jl])
    at = 20 + jl
    binary = memoryview(b"")
    if at + 8 <= len(raw):
        bl, bt = struct.unpack_from("<II", raw, at)
        if bt == 0x004E4942:
            binary = memoryview(raw)[at + 8 : at + 8 + bl]
    return doc, binary


def _raw(doc: dict, binary: memoryview, index: int) -> np.ndarray:
    """An accessor's values as stored: (count, components) of its own type."""
    acc = doc["accessors"][index]
    if "sparse" in acc or "bufferView" not in acc:
        raise ValueError("sparse or empty accessor")
    bv = doc["bufferViews"][acc["bufferView"]]
    if bv.get("buffer", 0) != 0:
        raise ValueError("accessor outside the binary chunk")
    dt = np.dtype(_DTYPE[acc["componentType"]]).newbyteorder("<")
    comps = _COMPS[acc["type"]]
    count = acc["count"]
    base = bv.get("byteOffset", 0) + acc.get("byteOffset", 0)
    stride = bv.get("byteStride") or comps * dt.itemsize
    if count == 0:
        return np.zeros((0, comps), dt)
    end = base + stride * (count - 1) + comps * dt.itemsize
    buf = np.frombuffer(binary[base:end], np.uint8)
    if stride == comps * dt.itemsize:
        return buf.view(dt).reshape(count, comps).copy()
    rows = np.lib.stride_tricks.as_strided(buf, shape=(count, comps * dt.itemsize), strides=(stride, 1))
    return np.ascontiguousarray(rows).view(dt).reshape(count, comps)


def _floats(doc: dict, index: int, raw: np.ndarray) -> np.ndarray:
    """An attribute as the floats it stands for (normalised integers as the viewer reads them)."""
    acc = doc["accessors"][index]
    if raw.dtype == np.float32:
        return raw
    if acc.get("normalized"):
        d = _NORM[acc["componentType"]]
        out = raw.astype(np.float64) / d
        if acc["componentType"] in (5120, 5122):
            out = np.maximum(out, -1.0)
        return out.astype(np.float32)
    return raw.astype(np.float32)


def _local(node: dict) -> np.ndarray:
    if "matrix" in node:
        return np.array(node["matrix"], np.float64).reshape(4, 4).T
    m = np.eye(4)
    if "scale" in node:
        m = np.diag([*node["scale"], 1.0]) @ m
    if "rotation" in node:
        x, y, z, w = node["rotation"]
        r = np.array(
            [
                [1 - 2 * (y * y + z * z), 2 * (x * y - z * w), 2 * (x * z + y * w)],
                [2 * (x * y + z * w), 1 - 2 * (x * x + z * z), 2 * (y * z - x * w)],
                [2 * (x * z - y * w), 2 * (y * z + x * w), 1 - 2 * (x * x + y * y)],
            ]
        )
        rm = np.eye(4)
        rm[:3, :3] = r
        m = rm @ m
    if "translation" in node:
        t = np.eye(4)
        t[:3, 3] = node["translation"]
        m = t @ m
    return m


# ------------------------------------------------------------ the parts ----


class _Prim:
    """One eligible primitive in world space: positions, its other attributes as stored, triangles."""

    __slots__ = ("node", "material", "pos", "attrs", "fmt", "tris", "breakable", "sig")

    def __init__(self, node, material, pos, attrs, fmt, tris, breakable=None):
        self.node = node
        self.material = material
        self.pos = pos  # (n, 3) float32, world
        self.attrs = attrs  # name -> (n, c) array as stored (or float32)
        self.fmt = fmt  # name -> (componentType, normalized, comps)
        self.tris = tris  # (m, 3) int64
        self.breakable = breakable  # the id of the breakable object it is, or None
        self.sig = (material, tuple(sorted((k, v) for k, v in fmt.items())), breakable)


def _role(name: str) -> str | None:
    m = _ROLE.match(name or "")
    return m.group(1).lower() if m else None


def _eligible_nodes(doc: dict, roles) -> list[tuple[int, np.ndarray]]:
    """The default scene's nodes to cut into cells, with their world matrices, in drawing order."""
    nodes = doc.get("nodes", [])
    scenes = doc.get("scenes") or []
    roots = scenes[doc.get("scene", 0)]["nodes"] if scenes else list(range(len(nodes)))
    out: list[tuple[int, np.ndarray]] = []
    seen = set()

    def visit(i, parent, depth):
        if depth > 64 or i in seen or i >= len(nodes):
            return
        seen.add(i)
        node = nodes[i]
        world = parent @ _local(node)
        if "mesh" in node and _node_ok(doc, node, roles):
            out.append((i, world))
        for c in node.get("children", []):
            visit(c, world, depth + 1)

    for r in roots:
        visit(r, np.eye(4), 0)
    return out


def _node_ok(doc: dict, node: dict, roles) -> bool:
    if "EXT_mesh_gpu_instancing" in node.get("extensions", {}) or "skin" in node or "weights" in node:
        return False
    if _role(node.get("name", "")) not in roles:
        return False
    mesh = doc["meshes"][node["mesh"]]
    if _HELPER.search(node.get("name", "")) or _HELPER.search(mesh.get("name", "")):
        return False
    prims = mesh.get("primitives", [])
    if not prims:
        return False
    for p in prims:
        if p.get("mode", 4) != 4 or "targets" in p or "POSITION" not in p["attributes"]:
            return False
        if p.get("extensions"):
            return False
        if not all(_ATTRS.match(a) for a in p["attributes"]):
            return False
        for a in p["attributes"].values():
            if "sparse" in doc["accessors"][a]:
                return False
    return True


def _read_prims(doc: dict, binary: memoryview, picked) -> list[_Prim]:
    prims: list[_Prim] = []
    for ni, world in picked:
        node = doc["nodes"][ni]
        said = _BREAKABLE.search(node.get("name", ""))
        ident = np.allclose(world, np.eye(4), rtol=0, atol=0)
        lin = world[:3, :3]
        nmat = None if ident else np.linalg.inv(lin).T
        for p in doc["meshes"][node["mesh"]]["primitives"]:
            att = p["attributes"]
            pos = _floats(doc, att["POSITION"], _raw(doc, binary, att["POSITION"]))
            n = len(pos)
            if not ident:
                w = pos.astype(np.float64) @ lin.T + world[:3, 3]
                pos = w.astype(np.float32)
            if "indices" in p:
                idx = _raw(doc, binary, p["indices"]).reshape(-1).astype(np.int64)
            else:
                idx = np.arange(n - n % 3, dtype=np.int64)
            idx = idx[: len(idx) - len(idx) % 3].reshape(-1, 3)
            if len(idx) == 0 or n == 0 or idx.max() >= n:
                continue
            attrs, fmt = {}, {}
            for name, ai in att.items():
                if name == "POSITION":
                    continue
                acc = doc["accessors"][ai]
                raw = _raw(doc, binary, ai)
                if len(raw) != n:
                    raw = None
                if raw is None:
                    continue
                if not ident and name in ("NORMAL", "TANGENT"):
                    f = _floats(doc, ai, raw).astype(np.float64)
                    v = f[:, :3] @ (nmat if name == "NORMAL" else lin).T
                    v /= np.maximum(np.linalg.norm(v, axis=1, keepdims=True), 1e-20)
                    if name == "TANGENT" and f.shape[1] == 4:
                        v = np.concatenate([v, f[:, 3:4]], axis=1)
                    raw = v.astype(np.float32)
                    fmt[name] = (5126, False, raw.shape[1])
                else:
                    fmt[name] = (acc["componentType"], bool(acc.get("normalized")), raw.shape[1])
                attrs[name] = raw
            prims.append(_Prim(ni, p.get("material"), pos, attrs, fmt, idx, said.group(1) if said else None))
    return prims


# ---------------------------------------------------------------- cells ----


def _split_cells(cx: np.ndarray, cz: np.ndarray, limit: int) -> np.ndarray:
    """A cell number per triangle: the map halved at the median along its longer side until each part is small."""
    cell = np.zeros(len(cx), np.int64)
    todo = [np.arange(len(cx))]
    done = []
    while todo:
        ids = todo.pop()
        if len(ids) <= limit:
            done.append(ids)
            continue
        x, z = cx[ids], cz[ids]
        axis = x if (x.max() - x.min()) >= (z.max() - z.min()) else z
        half = len(ids) // 2
        order = np.argpartition(axis, half)
        todo.append(ids[order[:half]])
        todo.append(ids[order[half:]])
    # Cells in the order of their first triangle, so the file reads in roughly the level's own order.
    done.sort(key=lambda a: int(a.min()))
    for k, ids in enumerate(done):
        cell[ids] = k
    return cell


def _canon_keys(p: np.ndarray, tris: np.ndarray) -> np.ndarray:
    """A key per triangle that is the same for the same three corner positions wound the same way."""
    a, b, c = p[tris[:, 0]], p[tris[:, 1]], p[tris[:, 2]]
    # Rotate so the lowest corner (x, then y, then z) comes first, as the viewer's findRepeats does.
    def less(u, v):
        return (u[:, 0] < v[:, 0]) | ((u[:, 0] == v[:, 0]) & ((u[:, 1] < v[:, 1]) | ((u[:, 1] == v[:, 1]) & (u[:, 2] < v[:, 2]))))

    ab, cb, ca = less(a, b), less(c, b), less(c, a)
    first_a = ab & ~ca
    first_b = ~ab & ~cb
    k = np.empty((len(tris), 9), np.float32)
    rot = np.where(first_a, 0, np.where(first_b, 1, 2))
    corners = np.stack([a, b, c], axis=1)  # (m, 3, 3)
    for j in range(3):
        k[:, j * 3 : j * 3 + 3] = corners[np.arange(len(tris)), (rot + j) % 3]
    return np.ascontiguousarray(k).view(np.dtype((np.void, 36))).reshape(-1)


def _exact_translation(pos: np.ndarray) -> np.ndarray:
    """
    The cell's placement: near its middle (x, z) and its floor (y), and such that every corner minus it, as a float,
    plus it again in float arithmetic, is the corner's own float again. An axis where no such value is found keeps 0.
    """
    lo, hi = pos.min(axis=0).astype(np.float64), pos.max(axis=0).astype(np.float64)
    want = np.array([(lo[0] + hi[0]) / 2, lo[1], (lo[2] + hi[2]) / 2])
    t = np.zeros(3, np.float32)
    for a in range(3):
        col = pos[:, a]
        ulp = float(np.max(np.spacing(np.abs(col)))) if len(col) else 0.0
        q = 2.0 ** math.ceil(math.log2(max(ulp, 2.0**-24)))
        for step in (q, q * 16, q * 256, 1.0, 16.0):
            cand = np.float32(math.floor(want[a] / step) * step if a == 1 else round(want[a] / step) * step)
            d = (col.astype(np.float64) - float(cand)).astype(np.float32)
            if np.array_equal(d + cand, col):
                t[a] = cand
                break
    return t


# --------------------------------------------------------- simplification ----


def _rot_min(t: np.ndarray) -> np.ndarray:
    """Triangles of vertex numbers turned so the smallest comes first, winding kept."""
    r = np.argmin(t, axis=1)
    i = np.arange(len(t))
    return np.stack([t[i, r], t[i, (r + 1) % 3], t[i, (r + 2) % 3]], axis=1)


def _cluster_ids(W: np.ndarray, size: float, lo: np.ndarray) -> np.ndarray:
    """Each welded vertex's grid box of `size`, numbered."""
    q = np.floor((W - lo) / size).astype(np.int64)
    dims = q.max(axis=0) + 1
    key = (q[:, 0] * dims[1] + q[:, 1]) * dims[2] + q[:, 2]
    _, cl = np.unique(key, return_inverse=True)
    return cl.reshape(-1)


def _cluster(W: np.ndarray, cl: np.ndarray) -> np.ndarray:
    """Each welded vertex's stand-in: of the vertices in its box, the one nearest their middle."""
    n = int(cl.max()) + 1
    cnt = np.bincount(cl, minlength=n).astype(np.float64)
    mid = np.stack([np.bincount(cl, W[:, a], minlength=n) for a in range(3)], axis=1) / cnt[:, None]
    d = np.sum((W - mid[cl]) ** 2, axis=1)
    order = np.lexsort((d, cl))
    rep = np.empty(n, np.int64)
    firsts = np.ones(len(order), bool)
    firsts[1:] = cl[order[1:]] != cl[order[:-1]]
    rep[cl[order[firsts]]] = order[firsts]
    return rep[cl]


def _cluster_for(W, wf, target, start, span, lo):
    """The grid size whose clustering leaves about `target` faces (a few halvings of the search), and its stand-ins."""

    def faces_left(cl):
        c = cl[wf]
        return int(((c[:, 0] != c[:, 1]) & (c[:, 1] != c[:, 2]) & (c[:, 0] != c[:, 2])).sum())

    a, b = start, start
    cl_b = _cluster_ids(W, b, lo)
    while faces_left(cl_b) > target and b < span:
        a, b = b, b * 2.0
        cl_b = _cluster_ids(W, b, lo)
    if not (b >= span and faces_left(cl_b) > target):
        for _ in range(5):
            m = math.sqrt(a * b)
            cl_m = _cluster_ids(W, m, lo)
            if faces_left(cl_m) > target:
                a = m
            else:
                b, cl_b = m, cl_m
    return b, _cluster(W, cl_b)


def _plane_error(W: np.ndarray, faces: np.ndarray, moved: np.ndarray, to: np.ndarray, border: np.ndarray) -> np.ndarray:
    """How far each moved corner lies off the simplified surface: to the nearest plane of a face at its new corner."""
    err = np.linalg.norm(W[moved] - W[to], axis=1)
    if len(faces) == 0 or len(moved) == 0:
        return err
    e1 = W[faces[:, 1]] - W[faces[:, 0]]
    e2 = W[faces[:, 2]] - W[faces[:, 0]]
    nrm = np.cross(e1, e2)
    ln = np.linalg.norm(nrm, axis=1)
    ok = ln > 0
    nrm[ok] /= ln[ok, None]
    # Faces at each welded vertex (CSR).
    fv = faces.reshape(-1)
    fid = np.repeat(np.arange(len(faces)), 3)
    order = np.argsort(fv, kind="stable")
    fv, fid = fv[order], fid[order]
    start = np.searchsorted(fv, to)
    stop = np.searchsorted(fv, to, side="right")
    deg = stop - start
    has = (deg > 0) & ~border[moved]
    if not has.any():
        return err
    rows = np.nonzero(has)[0]
    counts = deg[rows]
    rep = np.repeat(rows, counts)
    offs = np.arange(counts.sum()) - np.repeat(np.cumsum(counts) - counts, counts)
    f = fid[np.repeat(start[rows], counts) + offs]
    d = np.abs(np.einsum("ij,ij->i", W[moved[rep]] - W[faces[f, 0]], nrm[f]))
    d[~ok[f]] = np.inf
    best = np.full(len(moved), np.inf)
    np.minimum.at(best, rep, d)
    fin = has & np.isfinite(best)
    err[fin] = best[fin]
    return err


def _simplify_levels(pos, faces, group, uv, ratios, min_faces, quantile=0.98):
    """
    Coarser shapes of one cell, each about `ratios[k]` of its triangles: a list of (faces, error, face groups), and
    the corners added on the way (world positions, and the cell corner each copies its attributes from). Corner
    indices from ``len(pos)`` on are those added corners: a corner whose vertex moved where no corner of its
    material stood, copied with the new position.
    """
    n_base = len(pos)
    n_tri = len(faces)
    keys = np.ascontiguousarray(pos).view(np.dtype((np.void, 12))).reshape(-1)
    _, first, wid = np.unique(keys, return_index=True, return_inverse=True)
    wid = wid.reshape(-1).astype(np.int64)
    W = pos[first].astype(np.float64)
    nw = len(W)
    wf = wid[faces]
    keep = (wf[:, 0] != wf[:, 1]) & (wf[:, 1] != wf[:, 2]) & (wf[:, 0] != wf[:, 2])
    # Open edges of the welded cell: a corner on one moves the outline, so its whole move counts as error.
    k3 = wf[keep]
    e = np.sort(np.concatenate([k3[:, [0, 1]], k3[:, [1, 2]], k3[:, [2, 0]]]), axis=1)
    uk, cnt = np.unique(e[:, 0] * nw + e[:, 1], return_counts=True)
    open_e = uk[cnt == 1]
    border = np.zeros(nw, bool)
    border[open_e // nw] = True
    border[open_e % nw] = True

    # Corners by (material group, welded vertex), to find a corner of the same material at a vertex.
    # A corner no face uses (its face was a repeat) belongs to no group: it is never picked.
    corner_group = np.full(n_base, -1, np.int64)
    corner_group[faces.reshape(-1)] = np.repeat(group, 3)
    src_of = np.arange(n_base, dtype=np.int64)
    uvx = uv
    ck = corner_group * nw + wid
    corder = np.argsort(ck, kind="stable")
    cks = ck[corder]
    ext_w: list[np.ndarray] = []

    levels = []
    base_faces = faces[keep]
    base_group = group[keep]
    lo_w, hi_w = W.min(axis=0), W.max(axis=0)
    span = float(max(hi_w - lo_w)) or 1.0
    prev_count = len(base_faces)
    prev_size = span / 4096.0
    for r in ratios:
        target = max(int(n_tri * r), min_faces)
        if target >= prev_count * 0.8 or prev_count <= min_faces:
            break
        size, root = _cluster_for(W, wf[keep], target, prev_size, span, lo_w)
        if root is None:
            break
        prev_size = size
        rw = root[wid[base_faces]]
        live = (rw[:, 0] != rw[:, 1]) & (rw[:, 1] != rw[:, 2]) & (rw[:, 0] != rw[:, 2])
        # The same corners the same way round once: the first face of each.
        lr = np.nonzero(live)[0]
        if len(lr):
            ck3 = _rot_min(rw[lr])
            _, fidx = np.unique(ck3, axis=0, return_index=True)
            live = np.zeros(len(rw), bool)
            live[lr[np.sort(fidx)]] = True
        n_live = int(live.sum())
        if n_live == 0 or n_live >= prev_count * 0.9:
            continue
        cur_faces = base_faces
        new_faces = cur_faces[live].copy()
        new_group = base_group[live]
        rwl = rw[live]
        moved = wid[new_faces] != rwl
        mi, mj = np.nonzero(moved)
        if len(mi):
            src = new_faces[mi, mj]
            want = new_group[mi] * nw + rwl[mi, mj]
            lo = np.searchsorted(cks, want)
            hi = np.searchsorted(cks, want, side="right")
            pick = np.full(len(mi), -1, np.int64)
            single = (hi - lo) == 1
            pick[single] = corder[lo[single]]
            for q in np.nonzero((hi - lo) > 1)[0]:
                cand = corder[lo[q] : hi[q]]
                if uvx is not None:
                    dd = np.sum((uvx[cand].astype(np.float64) - uvx[src[q]]) ** 2, axis=1)
                    pick[q] = cand[int(np.argmin(dd))]
                else:
                    pick[q] = cand[0]
            none = np.nonzero(pick < 0)[0]
            if len(none):
                # One new corner per (material, vertex, source corner's own source): copies shared within the step.
                base = len(wid)
                s_src = src_of[src[none]]
                s_w = rwl[mi[none], mj[none]]
                s_g = new_group[mi[none]]
                key = np.stack([s_g, s_w, s_src], axis=1)
                ukey, inv = np.unique(key, axis=0, return_inverse=True)
                inv = inv.reshape(-1)
                pick[none] = base + inv
                add_src = ukey[:, 2]
                add_w = ukey[:, 1]
                ext_w.append(add_w)
                src_of = np.concatenate([src_of, add_src])
                wid = np.concatenate([wid, add_w])
                corner_group = np.concatenate([corner_group, ukey[:, 0]])
                if uvx is not None:
                    uvx = np.concatenate([uvx, uvx[add_src]])
                ck = corner_group * nw + wid
                corder = np.argsort(ck, kind="stable")
                cks = ck[corder]
            new_faces[mi, mj] = pick
        gone = np.nonzero(root != np.arange(nw))[0]
        err = _plane_error(W, rwl, gone, root[gone], border) if len(gone) else np.zeros(0)
        e_now = max(float(np.quantile(err, quantile)) if len(err) else 0.0, levels[-1][1] if levels else 0.0)
        levels.append((new_faces, e_now, new_group))
        prev_count = len(new_faces)
    ext_pos = W[np.concatenate(ext_w)].astype(np.float32) if ext_w else np.zeros((0, 3), np.float32)
    return levels, ext_pos, src_of[n_base:]


# ---------------------------------------------------------------- writer ----


class _Bin:
    """The new binary chunk: pieces appended 8-byte aligned, written out once."""

    def __init__(self):
        self.parts: list = []
        self.size = 0

    def add(self, data) -> tuple[int, int]:
        pad = (-self.size) % 8
        if pad:
            self.parts.append(b"\0" * pad)
            self.size += pad
        at = self.size
        mv = memoryview(data).cast("B") if not isinstance(data, (bytes, bytearray)) else data
        self.parts.append(mv)
        self.size += len(mv)
        return at, len(mv)


def _write(path: Path, doc: dict, binbuf: _Bin) -> None:
    pad = (-binbuf.size) % 4
    if pad:
        binbuf.parts.append(b"\0" * pad)
        binbuf.size += pad
    doc["buffers"] = [{"byteLength": binbuf.size}]
    js = json.dumps(doc, separators=(",", ":")).encode()
    js += b" " * ((-len(js)) % 4)
    total = 12 + 8 + len(js) + 8 + binbuf.size
    tmp = Path(str(path) + ".lodtmp")
    with open(tmp, "wb") as f:
        f.write(struct.pack("<III", 0x46546C67, 2, total))
        f.write(struct.pack("<II", len(js), 0x4E4F534A))
        f.write(js)
        f.write(struct.pack("<II", binbuf.size, 0x004E4942))
        for p in binbuf.parts:
            f.write(p)
    os.replace(tmp, path)


def _accessor(doc, binbuf, arr: np.ndarray, *, normalized=False, target=None, minmax=False) -> int:
    arr = np.ascontiguousarray(arr)
    if arr.ndim == 1:
        arr = arr.reshape(-1, 1)
    at, ln = binbuf.add(arr.astype(arr.dtype.newbyteorder("<"), copy=False).tobytes())
    bv = {"buffer": 0, "byteOffset": at, "byteLength": ln}
    if target:
        bv["target"] = target
    doc["bufferViews"].append(bv)
    acc = {"bufferView": len(doc["bufferViews"]) - 1, "componentType": _CTYPE[arr.dtype], "count": int(arr.shape[0]), "type": _TYPE[arr.shape[1]]}
    if normalized:
        acc["normalized"] = True
    if minmax and len(arr):
        acc["min"] = [float(v) for v in arr.min(axis=0)]
        acc["max"] = [float(v) for v in arr.max(axis=0)]
    doc["accessors"].append(acc)
    return len(doc["accessors"]) - 1


def _repack(doc: dict, binary: memoryview) -> _Bin:
    """Drop the meshes no node uses any more and every accessor, view and byte only they used; renumber the rest."""
    nodes = doc.get("nodes", [])
    meshes = doc.get("meshes", [])
    used_mesh = sorted({n["mesh"] for n in nodes if "mesh" in n} | {m for n in nodes for m in (n.get("extras", {}).get("lods") or []) if isinstance(m, int)})
    mesh_map = {old: new for new, old in enumerate(used_mesh)}
    for n in nodes:
        if "mesh" in n:
            n["mesh"] = mesh_map[n["mesh"]]
        ex = n.get("extras")
        if isinstance(ex, dict) and isinstance(ex.get("lods"), list):
            ex["lods"] = [mesh_map[m] for m in ex["lods"] if isinstance(m, int) and m in mesh_map]
    doc["meshes"] = [meshes[i] for i in used_mesh]

    # Accessors still referenced.
    used_acc: set[int] = set()

    def acc_ref(x):
        if isinstance(x, int):
            used_acc.add(x)

    for m in doc["meshes"]:
        for p in m.get("primitives", []):
            for v in p.get("attributes", {}).values():
                acc_ref(v)
            acc_ref(p.get("indices"))
            for t in p.get("targets", []) or []:
                for v in t.values():
                    acc_ref(v)
    for n in nodes:
        for v in (n.get("extensions", {}).get("EXT_mesh_gpu_instancing", {}).get("attributes", {}) or {}).values():
            acc_ref(v)
    for s in doc.get("skins", []) or []:
        acc_ref(s.get("inverseBindMatrices"))
    for a in doc.get("animations", []) or []:
        for s in a.get("samplers", []):
            acc_ref(s.get("input"))
            acc_ref(s.get("output"))
    accs = doc.get("accessors", [])
    acc_list = sorted(used_acc)
    acc_map = {old: new for new, old in enumerate(acc_list)}

    used_bv: set[int] = set()
    for i in acc_list:
        a = accs[i]
        if "bufferView" in a:
            used_bv.add(a["bufferView"])
        sp = a.get("sparse")
        if sp:
            used_bv.add(sp["indices"]["bufferView"])
            used_bv.add(sp["values"]["bufferView"])
    for im in doc.get("images", []) or []:
        if "bufferView" in im:
            used_bv.add(im["bufferView"])
    bvs = doc.get("bufferViews", [])
    bv_list = sorted(used_bv)
    bv_map = {old: new for new, old in enumerate(bv_list)}
    out = _Bin()
    new_bvs = []
    for i in bv_list:
        bv = dict(bvs[i])
        off = bv.get("byteOffset", 0)
        at, _ = out.add(binary[off : off + bv["byteLength"]])
        bv["byteOffset"] = at
        bv["buffer"] = 0
        new_bvs.append(bv)
    new_accs = []
    for i in acc_list:
        a = dict(accs[i])
        if "bufferView" in a:
            a["bufferView"] = bv_map[a["bufferView"]]
        if a.get("sparse"):
            sp = json.loads(json.dumps(a["sparse"]))
            sp["indices"]["bufferView"] = bv_map[sp["indices"]["bufferView"]]
            sp["values"]["bufferView"] = bv_map[sp["values"]["bufferView"]]
            a["sparse"] = sp
        new_accs.append(a)
    doc["accessors"] = new_accs
    doc["bufferViews"] = new_bvs
    for im in doc.get("images", []) or []:
        if "bufferView" in im:
            im["bufferView"] = bv_map[im["bufferView"]]

    def remap(x):
        return acc_map[x] if isinstance(x, int) else x

    for m in doc["meshes"]:
        for p in m.get("primitives", []):
            p["attributes"] = {k: remap(v) for k, v in p.get("attributes", {}).items()}
            if "indices" in p:
                p["indices"] = remap(p["indices"])
            if p.get("targets"):
                p["targets"] = [{k: remap(v) for k, v in t.items()} for t in p["targets"]]
    for n in nodes:
        inst = n.get("extensions", {}).get("EXT_mesh_gpu_instancing")
        if inst and inst.get("attributes"):
            inst["attributes"] = {k: remap(v) for k, v in inst["attributes"].items()}
    for s in doc.get("skins", []) or []:
        if "inverseBindMatrices" in s:
            s["inverseBindMatrices"] = remap(s["inverseBindMatrices"])
    for a in doc.get("animations", []) or []:
        for s in a.get("samplers", []):
            s["input"] = remap(s["input"])
            s["output"] = remap(s["output"])
    return out


# ------------------------------------------------------------- the step ----


def add_lod_steps(
    src: Path,
    dst: Path | None = None,
    *,
    cell_triangles: int = 120_000,
    ratios: tuple[float, ...] = (0.25, 0.0625, 0.015625),
    tolerance_px: float = 1.0,
    roles: tuple[str, ...] = ("structure",),
    min_triangles: int = 50_000,
    min_faces: int = 24,
    max_bytes: int = 2**32 - 2**26,
    log=None,
) -> dict:
    """
    Give the baked level `src` detail steps (see the module text) and write it to `dst` (default: in place).
    Returns what was done: ``{"cells", "triangles", "steps": [triangles per shape], "skipped": reason or None}``.
    A level that has them already, whose structures are fewer than `min_triangles`, or that would grow past
    `max_bytes` (a .glb holds 4 GiB), is left as it is.
    """
    t0 = time.time()
    src = Path(src)
    dst = Path(dst) if dst else src
    say = log or (lambda *_: None)
    doc, binary = read_glb(src)
    stats = {"cells": 0, "triangles": 0, "steps": [], "skipped": None, "seconds": 0.0}
    asset_extras = doc.setdefault("asset", {}).setdefault("extras", {})
    if isinstance(asset_extras, dict) and asset_extras.get("lodSteps"):
        stats["skipped"] = "has detail steps already"
        if dst != src:
            dst.write_bytes(src.read_bytes())
        return stats
    if any(b.get("uri") for b in doc.get("buffers", [])):
        stats["skipped"] = "external buffers"
        return stats
    picked = _eligible_nodes(doc, tuple(r.lower() for r in roles))
    prims = _read_prims(doc, binary, picked)
    n_tri = sum(len(p.tris) for p in prims)
    if n_tri < max(min_triangles, 1):
        stats["skipped"] = f"{n_tri} structure triangles, under {min_triangles}"
        if dst != src:
            dst.write_bytes(src.read_bytes())
        return stats
    say(f"lod steps: {len(picked)} structure nodes, {len(prims)} primitives, {n_tri:,} triangles")

    # Groups: (material, attribute formats, breakable object), in order of first appearance. A coarser shape's corner is
    # one of its own group, so every triangle of every shape belongs to one object; the file gets one primitive per
    # (material, attribute formats).
    sigs: dict = {}
    for p in prims:
        sigs.setdefault(p.sig, len(sigs))
    tri_prim = np.concatenate([np.full(len(p.tris), i, np.int64) for i, p in enumerate(prims)])
    tri_local = np.concatenate([np.arange(len(p.tris), dtype=np.int64) for p in prims])
    cxz = np.concatenate([(p.pos[p.tris].astype(np.float64).mean(axis=1))[:, [0, 2]] for p in prims])
    cell = _split_cells(cxz[:, 0], cxz[:, 1], cell_triangles)
    del cxz
    n_cells = int(cell.max()) + 1
    order = np.lexsort((tri_local, tri_prim, cell))
    cell_sorted = cell[order]
    bounds = np.searchsorted(cell_sorted, np.arange(n_cells + 1))

    doc.setdefault("bufferViews", [])
    doc.setdefault("accessors", [])
    # Old meshes off the converted nodes (their accessors go in the repack).
    for ni, _ in picked:
        doc["nodes"][ni].pop("mesh", None)
    binbuf = _repack(doc, binary)
    scene_roots = doc["scenes"][doc.get("scene", 0)]["nodes"] if doc.get("scenes") else None
    step_tris = [0] * (len(ratios) + 1)
    group_list = list(sigs.keys())
    repeats = 0

    for c in range(n_cells):
        rows = order[bounds[c] : bounds[c + 1]]
        if len(rows) == 0:
            continue
        rp = tri_prim[rows]
        rl = tri_local[rows]
        # The cell's corners, primitive by primitive, then grouped.
        runs = np.flatnonzero(np.diff(rp)) + 1
        starts = np.concatenate([[0], runs])
        ends = np.concatenate([runs, [len(rows)]])
        per_group: dict[int, list] = {}
        for s, e in zip(starts, ends):
            p = prims[int(rp[s])]
            t = p.tris[rl[s:e]]
            used, inv = np.unique(t.reshape(-1), return_inverse=True)
            per_group.setdefault(sigs[p.sig], []).append((p, used, inv.reshape(-1, 3)))
        # Group by group (in first-appearance order), the groups' vertices one after another.
        g_ids = sorted(per_group)
        pos_parts, faces_parts, group_parts = [], [], []
        attr_parts: dict[int, dict[str, list]] = {}
        v_off = 0
        for g in g_ids:
            for p, used, f in per_group[g]:
                pos_parts.append(p.pos[used])
                faces_parts.append(f + v_off)
                group_parts.append(np.full(len(f), g, np.int64))
                ad = attr_parts.setdefault(g, {})
                for name, arr in p.attrs.items():
                    ad.setdefault(name, []).append(arr[used])
                v_off += len(used)
        pos = np.concatenate(pos_parts)
        faces = np.concatenate(faces_parts)
        fgroup = np.concatenate(group_parts)
        # Repeats (same corners, same winding, any part): the first kept, as the viewer does with baked triangles.
        keys = _canon_keys(pos, faces)
        _, first_idx = np.unique(keys, return_index=True)
        if len(first_idx) < len(faces):
            keep = np.zeros(len(faces), bool)
            keep[first_idx] = True
            repeats += int(len(faces) - keep.sum())
            faces, fgroup = faces[keep], fgroup[keep]
        group_attr_names = {g: sorted(attr_parts.get(g, {}).keys()) for g in g_ids}
        # Per-vertex attribute arrays per group (vertices of a group are contiguous).
        g_vrange = {}
        at = 0
        for g in g_ids:
            nv = sum(len(u) for _, u, _ in per_group[g])
            g_vrange[g] = (at, at + nv)
            at += nv
        g_attr = {g: {name: np.concatenate(attr_parts[g][name]) for name in group_attr_names[g]} for g in g_ids}
        uv_all = None
        if all("TEXCOORD_0" in g_attr[g] for g in g_ids):
            uv_all = np.concatenate([_uv_float(group_list[g], g_attr[g]["TEXCOORD_0"]) for g in g_ids])

        T = _exact_translation(pos)
        local = (pos.astype(np.float64) - T.astype(np.float64)).astype(np.float32)

        levels, ext_pos, ext_src = _simplify_levels(pos, faces, fgroup, uv_all, ratios, min_faces)
        ext_local = (ext_pos.astype(np.float64) - T.astype(np.float64)).astype(np.float32)
        shapes = [(faces, 0.0, fgroup)] + levels
        # The cell's breakable objects, numbered from 1 (`extras.breakables`).
        objects = list(dict.fromkeys(group_list[g][2] for g in g_ids if group_list[g][2] is not None))
        number = {b: i + 1 for i, b in enumerate(objects)}
        mesh_ids = []
        n_base = len(pos)
        for li, (lf, _err, lg) in enumerate(shapes):
            out: dict[tuple, list] = {}
            for g in g_ids:
                sel = lf[lg == g]
                if len(sel) == 0:
                    continue
                used, inv = np.unique(sel.reshape(-1), return_inverse=True)
                inv = inv.reshape(-1, 3)
                orig = used < n_base
                src_idx = used.copy()
                src_idx[~orig] = ext_src[used[~orig] - n_base]
                p_local = np.empty((len(used), 3), np.float32)
                p_local[orig] = local[used[orig]]
                p_local[~orig] = ext_local[used[~orig] - n_base]
                g0, _ = g_vrange[g]
                attr = {name: g_attr[g][name][_to_group(src_idx, g0, len(g_attr[g][name]))] for name in group_attr_names[g]}
                if objects:
                    attr["_BREAKABLE"] = np.full((len(used), 1), number.get(group_list[g][2], 0), np.uint32)
                out.setdefault(group_list[g][:2], []).append((p_local, attr, inv))
            prims_out = []
            for (material, fmts), runs in out.items():
                offs = np.cumsum([0] + [len(p) for p, _, _ in runs])
                p_local = np.concatenate([p for p, _, _ in runs])
                attr = {name: np.concatenate([a[name] for _, a, _ in runs]) for name in runs[0][1]}
                inv = np.concatenate([f + offs[i] for i, (_, _, f) in enumerate(runs)])
                prims_out.append(_prim_json(doc, binbuf, material, fmts, p_local, attr, inv))
            step_tris[li] += len(lf)
            doc["meshes"].append({"name": f"lod cell {c} step {li}", "primitives": prims_out})
            mesh_ids.append(len(doc["meshes"]) - 1)
        errs = [s[1] for s in shapes]
        dists = []
        for li in range(len(shapes) - 1):
            d = errs[li + 1] * REF_FOCAL_PX / max(tolerance_px, 1e-6)
            d = max(d, 1.0, (dists[-1] * 1.01) if dists else 0.0)
            dists.append(round(d, 3))
        tr = _accessor(doc, binbuf, T.reshape(1, 3))
        name = f"lod cell {c}"
        node = {
            "name": f"props:{name}",
            "mesh": mesh_ids[0],
            "extensions": {"EXT_mesh_gpu_instancing": {"attributes": {"TRANSLATION": tr}}},
            "extras": {
                "kind": name,
                "lods": mesh_ids[1:],
                "levels": ["full"] + [f"1/{round(1 / r)}" for r in ratios[: len(shapes) - 1]],
                "drawAs": "structure",
                "lodSource": "simplified",
                "height": float(local[:, 1].max()) if len(local) else 0.0,
            },
        }
        if dists:
            node["extras"]["lodDistances"] = dists
        if objects:
            node["extras"]["breakables"] = objects
        doc["nodes"].append(node)
        if scene_roots is not None:
            scene_roots.append(len(doc["nodes"]) - 1)
        stats["cells"] += 1

    used = doc.setdefault("extensionsUsed", [])
    if "EXT_mesh_gpu_instancing" not in used:
        used.append("EXT_mesh_gpu_instancing")
    stats["triangles"] = n_tri
    stats["steps"] = [s for s in step_tris if s]
    stats["repeats"] = repeats
    asset_extras["lodSteps"] = {
        "version": LOD_STEPS_VERSION,
        "cells": stats["cells"],
        "triangles": stats["steps"],
        "tolerancePx": tolerance_px,
    }
    if binbuf.size + len(json.dumps(doc, separators=(",", ":"))) + 64 > max_bytes:
        stats.update(cells=0, steps=[], skipped=f"would grow past {max_bytes} bytes")
        if dst != src:
            dst.write_bytes(src.read_bytes())
        say(f"lod steps: left out, the level would grow past {max_bytes} bytes")
        return stats
    _write(dst, doc, binbuf)
    stats["seconds"] = round(time.time() - t0, 1)
    say(f"lod steps: {stats['cells']} cells, triangles by step {stats['steps']}, {repeats} repeats left out, {stats['seconds']} s")
    return stats


def _uv_float(sig, arr: np.ndarray) -> np.ndarray:
    fmt = dict(sig[1]).get("TEXCOORD_0")
    if arr.dtype == np.float32:
        return arr
    if fmt and fmt[1]:
        return arr.astype(np.float32) / np.float32(_NORM[fmt[0]])
    return arr.astype(np.float32)


def _to_group(src_idx: np.ndarray, g0: int, n: int) -> np.ndarray:
    out = src_idx - g0
    if out.min(initial=0) < 0 or out.max(initial=0) >= n:
        raise AssertionError("a corner taken from another material")
    return out


def _prim_json(doc, binbuf, material, fmts, p_local, attr, faces) -> dict:
    fmts = {**dict(fmts), "_BREAKABLE": (5125, False, 1)}
    att = {"POSITION": _accessor(doc, binbuf, p_local, target=34962, minmax=True)}
    for name, arr in attr.items():
        ct, normalized, _c = fmts[name]
        att[name] = _accessor(doc, binbuf, arr, normalized=normalized, target=34962)
    nv = len(p_local)
    idx = faces.reshape(-1).astype(np.uint16 if nv < 65536 else np.uint32)
    prim = {"attributes": att, "indices": _accessor(doc, binbuf, idx, target=34963), "mode": 4}
    if material is not None:
        prim["material"] = material
    return prim


def main(argv=None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="heat3d_gamefiles lod-steps", description="give a baked level's structures detail steps")
    ap.add_argument("glb", type=Path)
    ap.add_argument("-o", "--out", type=Path, default=None, help="write here (default: in place)")
    ap.add_argument("--cell-triangles", type=int, default=120_000)
    ap.add_argument("--tolerance-px", type=float, default=1.0)
    a = ap.parse_args(argv)
    st = add_lod_steps(a.glb, a.out, cell_triangles=a.cell_triangles, tolerance_px=a.tolerance_px, log=print)
    print(json.dumps(st))
    return 0
