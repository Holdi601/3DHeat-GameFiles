"""
Detail steps for a baked level (lodcells.py): structures cut into cells, each a placed kind whose finest shape is
the cell's own triangles exactly as baked and whose coarser shapes are simplified, with distances for the viewer.

The level here is synthetic: a ground plate, a street of finely cut houses with a texture seam and two materials,
a repeated (doubled) wall, a collision helper and a primitive with layer weights. No game files.
"""

from __future__ import annotations

import json
import struct

import numpy as np
import pytest

from heat3d_gamefiles import lodcells as L


def _box(x0, z0, w, d, h, n):
    """A house: four walls and a roof, each an n x n grid (so there is something to simplify), UVs per face."""
    pos, uv, nrm, tri = [], [], [], []

    def face(o, u, v, normal):
        base = len(pos)
        for j in range(n + 1):
            for i in range(n + 1):
                pos.append(np.array(o) + np.array(u) * (i / n) + np.array(v) * (j / n))
                uv.append((i / n, j / n))
                nrm.append(normal)
        for j in range(n):
            for i in range(n):
                a = base + j * (n + 1) + i
                tri.append((a, a + 1, a + n + 2))
                tri.append((a, a + n + 2, a + n + 1))

    face((x0, 0, z0), (w, 0, 0), (0, h, 0), (0, 0, -1))
    face((x0 + w, 0, z0), (0, 0, d), (0, h, 0), (1, 0, 0))
    face((x0 + w, 0, z0 + d), (-w, 0, 0), (0, h, 0), (0, 0, 1))
    face((x0, 0, z0 + d), (0, 0, -d), (0, h, 0), (-1, 0, 0))
    face((x0, h, z0), (0, 0, d), (w, 0, 0), (0, 1, 0))
    return (np.array(pos, np.float32), np.array(uv, np.float32), np.array(nrm, np.float32), np.array(tri, np.uint32))


class _Doc:
    def __init__(self):
        self.doc = {"asset": {"version": "2.0"}, "scene": 0, "scenes": [{"nodes": []}], "nodes": [], "meshes": [], "accessors": [], "bufferViews": [], "materials": [{"name": "brick"}, {"name": "roof"}], "images": [], "textures": []}
        self.bin = bytearray()

    def view(self, data: bytes) -> int:
        self.bin += b"\0" * ((-len(self.bin)) % 8)
        self.doc["bufferViews"].append({"buffer": 0, "byteOffset": len(self.bin), "byteLength": len(data)})
        self.bin += data
        return len(self.doc["bufferViews"]) - 1

    def acc(self, arr, ctype, kind, normalized=False):
        a = {"bufferView": self.view(np.ascontiguousarray(arr).tobytes()), "componentType": ctype, "count": len(arr), "type": kind}
        if normalized:
            a["normalized"] = True
        if ctype == 5126 and kind == "VEC3":
            a["min"] = arr.min(axis=0).tolist()
            a["max"] = arr.max(axis=0).tolist()
        self.doc["accessors"].append(a)
        return len(self.doc["accessors"]) - 1

    def node(self, name, prims, matrix=None):
        self.doc["meshes"].append({"name": name, "primitives": prims})
        n = {"name": name, "mesh": len(self.doc["meshes"]) - 1}
        if matrix is not None:
            n["matrix"] = matrix
        self.doc["nodes"].append(n)
        self.doc["scenes"][0]["nodes"].append(len(self.doc["nodes"]) - 1)

    def prim(self, pos, uv, nrm, tri, material, extra=None):
        att = {"POSITION": self.acc(pos, 5126, "VEC3"), "NORMAL": self.acc(np.round(nrm * 127).astype(np.int8), 5120, "VEC3", True), "TEXCOORD_0": self.acc(uv, 5126, "VEC2")}
        att.update(extra or {})
        return {"attributes": att, "indices": self.acc(tri.reshape(-1), 5125, "SCALAR"), "material": material, "mode": 4}

    def save(self, path):
        self.doc["buffers"] = [{"byteLength": len(self.bin)}]
        js = json.dumps(self.doc).encode()
        js += b" " * ((-len(js)) % 4)
        self.bin += b"\0" * ((-len(self.bin)) % 4)
        with open(path, "wb") as f:
            f.write(struct.pack("<III", 0x46546C67, 2, 28 + len(js) + len(self.bin)))
            f.write(struct.pack("<II", len(js), 0x4E4F534A) + js)
            f.write(struct.pack("<II", len(self.bin), 0x004E4942) + bytes(self.bin))


@pytest.fixture()
def town(tmp_path):
    d = _Doc()
    image = d.view(b"\x89PNG fake image bytes kept as they are")
    d.doc["images"].append({"bufferView": image, "mimeType": "image/png"})
    gx = np.array([[0, 0, 0], [400, 0, 0], [400, 0, 400], [0, 0, 400]], np.float32) - [10, 0, 10]
    d.node("ground:plate", [d.prim(gx, np.zeros((4, 2), np.float32), np.tile([0, 1, 0], (4, 1)).astype(np.float32), np.array([[0, 2, 1], [0, 3, 2]], np.uint32), 0)])
    for k in range(12):
        x0, z0 = 30.0 * (k % 4), 30.0 * (k // 4)
        pos, uv, nrm, tri = _box(x0, z0, 12, 9, 7, 16)
        walls, roof = tri[: len(tri) * 4 // 5], tri[len(tri) * 4 // 5 :]
        d.node(f"structure:house {k}", [d.prim(pos, uv, nrm, walls, 0), d.prim(pos, uv, nrm, roof, 1)])
    # A wall placed twice on one spot (a repeat), moved by its node.
    pos, uv, nrm, tri = _box(0, 0, 4, 0.3, 3, 4)
    m = [1, 0, 0, 0, 0, 1, 0, 0, 0, 0, 1, 0, 200.5, 0, 50.25, 1]
    d.node("structure:wall", [d.prim(pos, uv, nrm, tri, 0)], m)
    d.node("structure:wall again", [d.prim(pos, uv, nrm, tri, 0)], m)
    # The same wall a third time in another material: dropped as a repeat, its corners used by no face, never
    # picked for a coarser shape of the first wall's material (they once were: "a corner taken from another material").
    d.node("structure:wall roofed", [d.prim(pos, uv, nrm, tri, 1)], m)
    # A helper the viewer never draws, and a primitive with layer weights: both stay baked.
    d.node("structure:block collision", [d.prim(pos, uv, nrm, tri, 0)])
    w = d.acc(np.tile([255, 0, 0, 0], (len(pos), 1)).astype(np.uint8), 5121, "VEC4", True)
    d.node("structure:blended", [d.prim(pos, uv, nrm, tri, 0, {"_LAYER_WEIGHTS": w})])
    src = tmp_path / "town.glb"
    d.save(src)
    return src


def _corner_rows(doc, binary, prims):
    """Every triangle as its three corners' bits (position with -0 as 0, then each attribute's bytes) and material."""
    rows = []
    for p in prims:
        cols = [(p.pos + np.float32(0)).view(np.uint32).astype(np.int64)]
        for k in sorted(p.attrs):
            cols.append(np.ascontiguousarray(p.attrs[k]).view(np.uint8).reshape(len(p.pos), -1).astype(np.int64))
        v = np.concatenate(cols, axis=1)
        v = np.pad(v, ((0, 0), (0, 40 - v.shape[1])), constant_values=-2)
        rows.append(np.concatenate([v[p.tris[:, 0]], v[p.tris[:, 1]], v[p.tris[:, 2]], np.full((len(p.tris), 1), p.material)], axis=1))
    return np.concatenate(rows)


def _cells(doc):
    return [n for n in doc["nodes"] if n.get("extras", {}).get("lodSource") == "simplified"]


def _shape_prims(doc, binary, node, mesh):
    t = L._raw(doc, binary, node["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]["TRANSLATION"])[0]
    out = []
    for p in doc["meshes"][mesh]["primitives"]:
        a = p["attributes"]
        pos = (L._raw(doc, binary, a["POSITION"]) + t).astype(np.float32)
        attrs = {k: L._raw(doc, binary, v) for k, v in a.items() if k != "POSITION"}
        tri = L._raw(doc, binary, p["indices"]).reshape(-1, 3).astype(np.int64)
        out.append(L._Prim(0, p["material"], pos, attrs, {}, tri))
    return out


def test_finest_shapes_are_the_baked_triangles_bit_for_bit(town, tmp_path):
    out = tmp_path / "out.glb"
    st = L.add_lod_steps(town, out, cell_triangles=4000, min_triangles=1000)
    assert st["skipped"] is None and st["cells"] >= 3
    d0, b0 = L.read_glb(town)
    before = L._read_prims(d0, b0, L._eligible_nodes(d0, ("structure",)))
    d1, b1 = L.read_glb(out)
    after = [p for n in _cells(d1) for p in _shape_prims(d1, b1, n, n["mesh"])]
    a, b = _corner_rows(d0, b0, before), _corner_rows(d1, b1, after)
    # The doubled wall is drawn once (the viewer drops repeats of baked triangles the same way).
    assert st["repeats"] == 2 * 5 * 4 * 4 * 2
    assert len(b) == len(a) - st["repeats"]
    # Every finest triangle is one of the baked ones, bit for bit; the baked ones not drawn are the repeats.
    v = np.dtype((np.void, a.dtype.itemsize * a.shape[1]))
    sa = np.ascontiguousarray(a).view(v).ravel()
    sb = np.ascontiguousarray(b).view(v).ravel()
    assert np.isin(sb, sa).all()
    assert len(np.unique(sb)) == len(sb)
    assert len(np.unique(sa)) - len(sb) == 5 * 4 * 4 * 2  # the wall in the other material


def test_steps_get_coarser_with_rising_distances_and_keep_materials(town, tmp_path):
    out = tmp_path / "out.glb"
    L.add_lod_steps(town, out, cell_triangles=4000, min_triangles=1000)
    d1, b1 = L.read_glb(out)
    for n in _cells(d1):
        ex = n["extras"]
        assert ex["drawAs"] == "structure" and n["name"].startswith("props:")
        assert len(ex["lods"]) >= 2
        assert ex["levels"][0] == "full" and len(ex["levels"]) == len(ex["lods"]) + 1
        dist = ex["lodDistances"]
        assert len(dist) == len(ex["lods"]) and all(b > a for a, b in zip(dist, dist[1:])) and dist[0] >= 1.0
        counts = [sum(d1["accessors"][p["indices"]]["count"] for p in d1["meshes"][m]["primitives"]) for m in [n["mesh"], *ex["lods"]]]
        assert all(b < a for a, b in zip(counts, counts[1:])), counts
        mats = {p["material"] for p in d1["meshes"][n["mesh"]]["primitives"]}
        for m in ex["lods"]:
            assert {p["material"] for p in d1["meshes"][m]["primitives"]} <= mats
        # Every corner of a coarser shape carries attributes some corner of the finest of its material had.
        fine = _shape_prims(d1, b1, n, n["mesh"])
        for m in ex["lods"]:
            for p in _shape_prims(d1, b1, n, m):
                same = [q for q in fine if q.material == p.material]
                uv_f = np.unique(np.concatenate([q.attrs["TEXCOORD_0"] for q in same]), axis=0)
                uv_c = np.unique(p.attrs["TEXCOORD_0"], axis=0)
                hit = (uv_c[:, None, :] == uv_f[None, :, :]).all(axis=2).any(axis=1)
                assert hit.all()
                assert len(p.pos) and np.isfinite(p.pos).all()
                # A corner moves at most one grid box off a corner of the finest shape.
                assert p.pos.min() >= min(q.pos.min() for q in fine) - 1e-3


def test_everything_else_is_left_as_it_was(town, tmp_path):
    out = tmp_path / "out.glb"
    L.add_lod_steps(town, out, cell_triangles=4000, min_triangles=1000)
    d0, b0 = L.read_glb(town)
    d1, b1 = L.read_glb(out)
    names = [n.get("name") for n in d1["nodes"] if "mesh" in n and not n.get("extras", {}).get("lodSource")]
    assert names == ["ground:plate", "structure:block collision", "structure:blended"]
    # Converted nodes stay in the tree without their mesh.
    assert [n["name"] for n in d1["nodes"][: len(d0["nodes"])]] == [n["name"] for n in d0["nodes"]]
    for name in names:
        n0 = next(n for n in d0["nodes"] if n.get("name") == name)
        n1 = next(n for n in d1["nodes"] if n.get("name") == name)
        for p0, p1 in zip(d0["meshes"][n0["mesh"]]["primitives"], d1["meshes"][n1["mesh"]]["primitives"]):
            for k in p0["attributes"]:
                assert (L._raw(d0, b0, p0["attributes"][k]) == L._raw(d1, b1, p1["attributes"][k])).all()
    im0, im1 = d0["images"][0], d1["images"][0]
    v0, v1 = d0["bufferViews"][im0["bufferView"]], d1["bufferViews"][im1["bufferView"]]
    assert bytes(b0[v0["byteOffset"] : v0["byteOffset"] + v0["byteLength"]]) == bytes(b1[v1["byteOffset"] : v1["byteOffset"] + v1["byteLength"]])
    assert d1["materials"] == d0["materials"]
    assert "EXT_mesh_gpu_instancing" in d1["extensionsUsed"]
    assert all(i < len(d1["nodes"]) for i in d1["scenes"][0]["nodes"])
    assert d1["asset"]["extras"]["lodSteps"]["version"] == L.LOD_STEPS_VERSION


def test_a_second_run_and_a_small_level_change_nothing(town, tmp_path):
    out = tmp_path / "out.glb"
    L.add_lod_steps(town, out, cell_triangles=4000, min_triangles=1000)
    again = tmp_path / "again.glb"
    st = L.add_lod_steps(out, again, cell_triangles=4000, min_triangles=1000)
    assert st["skipped"] == "has detail steps already"
    assert again.read_bytes() == out.read_bytes()
    small = tmp_path / "small.glb"
    st = L.add_lod_steps(town, small, min_triangles=10_000_000)
    assert st["skipped"].endswith("under 10000000")
    assert small.read_bytes() == town.read_bytes()
    big = tmp_path / "big.glb"
    st = L.add_lod_steps(town, big, cell_triangles=4000, min_triangles=1000, max_bytes=1000)
    assert st["skipped"].startswith("would grow past") and big.read_bytes() == town.read_bytes()


def test_in_place_and_a_whole_file(town, tmp_path):
    copy = tmp_path / "copy.glb"
    copy.write_bytes(town.read_bytes())
    L.add_lod_steps(copy, cell_triangles=4000, min_triangles=1000)
    raw = copy.read_bytes()
    magic, version, total = struct.unpack_from("<III", raw, 0)
    assert (magic, version, total) == (0x46546C67, 2, len(raw))
    d, b = L.read_glb(copy)
    for a in d["accessors"]:
        v = d["bufferViews"][a["bufferView"]]
        assert v["byteOffset"] + v["byteLength"] <= len(b)
    assert not (tmp_path / "copy.glb.lodtmp").exists()


def test_a_breakable_object_stays_one_in_every_shape(tmp_path):
    d = _Doc()
    boxes = {}
    for k in range(4):
        # Houses wall to wall: their corners weld, and still none takes the other's.
        pos, uv, nrm, tri = _box(12.0 * k, 0, 12, 9, 7, 16)
        d.node(f"structure:house {k}" + (f" breakable {70 + k}" if k != 2 else ""), [d.prim(pos, uv, nrm, tri, k % 2)])
        boxes[k] = len(tri)
    src, out = tmp_path / "b.glb", tmp_path / "out.glb"
    d.save(src)
    st = L.add_lod_steps(src, out, min_triangles=100)
    assert st["cells"] == 1 and len(st["steps"]) >= 3
    doc, b = L.read_glb(out)
    n = _cells(doc)[0]
    ids = n["extras"]["breakables"]
    assert ids == ["70", "71", "73"]
    for step, mesh in enumerate([n["mesh"], *n["extras"]["lods"]]):
        prims = _shape_prims(doc, b, n, mesh)
        assert len(prims) == 2  # one a material, as without breakable objects
        seen = {}
        for p in prims:
            of = p.attrs["_BREAKABLE"].reshape(-1)
            assert (of[p.tris] == of[p.tris[:, :1]]).all()
            for i in np.unique(of):
                seen[int(i)] = int((of[p.tris[:, 0]] == i).sum())
        assert sorted(seen) == [0, 1, 2, 3]
        if step == 0:
            assert seen == {1: boxes[0], 2: boxes[1], 0: boxes[2], 3: boxes[3]}


def test_translation_keeps_every_corner_exact():
    rng = np.random.default_rng(1)
    pos = (rng.random((5000, 3)) * [37.3, 9.1, 41.7] + [1234.567, -3.2, -876.5]).astype(np.float32)
    pos[0] = [1234.567, 0.0, -876.5]
    t = L._exact_translation(pos)
    local = (pos.astype(np.float64) - t.astype(np.float64)).astype(np.float32)
    assert ((local + t) == pos).all()
    # Near the middle of the cell, not at the origin.
    assert abs(t[0] - 1253) < 2 and abs(t[2] + 856) < 2


def test_a_corner_no_face_uses_is_never_picked():
    # Corners whose only face was a repeat stand first, on the same spots and UVs as the drawn ones: a coarser shape
    # must take the drawn corners (an unused corner of another material's range broke the write).
    n = 24
    g = np.stack(np.meshgrid(np.arange(n + 1), np.arange(n + 1), indexing="ij"), -1).reshape(-1, 2).astype(np.float32)
    pos1 = np.stack([g[:, 0], np.sin(g[:, 0]) * 0.1, g[:, 1]], 1).astype(np.float32)
    uv1 = (g / n).astype(np.float32)
    k = len(pos1)
    pos = np.concatenate([pos1, pos1])
    uv = np.concatenate([uv1, uv1])
    q = (np.arange(n)[:, None] * (n + 1) + np.arange(n)[None, :]).reshape(-1)
    faces = np.concatenate([np.stack([q, q + 1, q + n + 2], 1), np.stack([q, q + n + 2, q + n + 1], 1)]) + k
    group = np.zeros(len(faces), np.int64)
    levels, ext_pos, ext_src = L._simplify_levels(pos, faces, group, uv, (0.25, 0.0625), 8)
    assert levels
    for f, _err, _g in levels:
        orig = f[f < len(pos)]
        assert (orig >= k).all()
    assert (ext_src >= k).all()
