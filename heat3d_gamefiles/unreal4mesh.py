"""
Cooked Unreal 4 meshes (`unreal4.py` packages): the vertex and index buffers
of each level of detail of a `StaticMesh`, and of a `SkeletalMesh`.

**Static meshes** are read in the order `UStaticMesh::Serialize` and
`FStaticMeshRenderData::Serialize` write a cooked mesh in Unreal 4.23-4.27:
after the tagged properties, strip flags, `bCooked`, the `BodySetup` and
`NavCollision` references, the lighting GUID and the sockets, then per level
of detail its sections, the maximum deviation, the cooked-out and inlined
flags and (inlined) the position, tangent/UV and colour buffers and the index
buffers, then the mesh's bounds. Fields that differ between 4.2x versions
(how many flags a section carries, whether an index buffer carries its
"expand to 32 bits" flag, whether an adjacency buffer follows) are tried in
turn and the reading that lands on a well-formed next level wins.

**Skeletal meshes** (and any static mesh the walk above cannot read) are
found by the shape of their buffers, which is distinctive enough to search
for: a position buffer is `[stride 12][n][element size 12][n]` followed by
`12 n` bytes, and its index buffer is the nearest well-formed index array
before it whose indices all fall inside the `n` vertices. Sections are not
read on that path; the mesh is one section.

Positions are Unreal's: centimetres, X forward, Y right, Z up.
"""

from __future__ import annotations

import struct

import numpy as np

from .unreal4 import ObjectRef, Package4, Reader, UE4Error
from .unrealmesh import Lod, MeshError, Section, StaticMesh

POSITION_HEAD = struct.Struct("<IIii")
STRIDE_12 = struct.pack("<I", 12)


def _index_buffer(r: Reader, expand: bool) -> np.ndarray:
    wide = r.u32()
    if wide > 1:
        raise MeshError("index width flag is not a flag")
    size, count, raw = r.bulk()
    if size != 1:
        raise MeshError(f"index storage of {size}-byte elements")
    if expand:
        if r.u32() > 1:
            raise MeshError("expand flag is not a flag")
    return np.frombuffer(raw, dtype="<u4" if wide else "<u2").astype(np.int64)


def _sampler(r: Reader) -> None:
    n = r.i32()
    if not 0 <= n <= 1 << 26:
        raise MeshError("sampler size")
    r.skip(4 * n)
    n = r.i32()
    if not 0 <= n <= 1 << 26:
        raise MeshError("sampler size")
    r.skip(4 * n)
    r.f32()


def _sections(r: Reader, flags: int) -> list[Section]:
    count = r.i32()
    if not 0 < count <= 4096:
        raise MeshError(f"{count} sections")
    out = []
    for _ in range(count):
        material, first, triangles, lo, hi = r.take("<iIIII")
        for _f in range(flags):
            if r.u32() > 1:
                raise MeshError("section flag is not a flag")
        if material < 0 or material > 4096 or hi < lo or triangles > 1 << 26:
            raise MeshError("section out of range")
        out.append(Section(material, first, triangles))
    return out


def _lod(r: Reader, flags: int, expand: bool, adjacency: bool) -> Lod | None:
    strip = r.take("<H")
    sections = _sections(r, flags)
    deviation = r.f32()
    if not (deviation == deviation) or abs(deviation) > 1e6:
        raise MeshError("maximum deviation is not a number")
    cooked_out, inlined = r.u32(), r.u32()
    if cooked_out > 1 or inlined > 1:
        raise MeshError("level of detail flags are not flags")
    if cooked_out:
        return None
    if not inlined:
        raise MeshError("level of detail is streamed (in the .ubulk)")
    buffer_strip = r.take("<H")
    stride, vertices = r.u32(), r.u32()
    size, n, raw = r.bulk()
    if stride != 12 or size != 12 or n != vertices:
        raise MeshError(f"position buffer of {n} x {size} for {vertices} vertices")
    positions = np.frombuffer(raw, dtype="<f4").reshape(-1, 3)
    r.take("<H")
    channels, n2, full_uvs, _high = r.take("<IIII")
    if n2 != vertices or channels > 8 or full_uvs > 1:
        raise MeshError("tangent/UV buffer does not fit")
    r.bulk()  # tangents
    uv_size, uv_count, uv_raw = r.bulk()
    uvs = table = None
    if channels and uv_size == (8 if full_uvs else 4) and uv_count == vertices * channels:
        table = np.frombuffer(uv_raw, dtype="<f4" if full_uvs else "<f2").reshape(vertices, channels, 2).astype(np.float32)
        uvs = table[:, 0, :]
    r.take("<H")
    _colour_stride, colours = r.u32(), r.u32()
    if colours:
        r.bulk()
    indices = _index_buffer(r, expand)
    if len(indices) % 3 or (len(indices) and indices.max() >= vertices):
        raise MeshError("index buffer does not fit the vertices")
    strip_class = buffer_strip >> 8
    if not strip_class & 2:  # CDSF_ReversedIndexBuffer
        _index_buffer(r, expand)
    _index_buffer(r, expand)  # depth only
    if not strip_class & 2:
        _index_buffer(r, expand)
    if adjacency and not strip_class & 1:  # CDSF_AdjacencyData
        _index_buffer(r, expand)
    for _ in range(len(sections) + 1):
        _sampler(r)
    r.skip(12)  # buffer sizes
    del strip
    return Lod(positions=positions, faces=indices.reshape(-1, 3), sections=sections, uvs=uvs, channels=table)


def _tail(data: bytes, at: int, window: int = 160) -> tuple[tuple, list[float]]:
    """
    The mesh's bounds and its levels' screen sizes, after the last level.

    Between the last level and the bounds 4.2x versions write a varying run
    (more buffer sizes, the inlined level count, a ray tracing flag, one
    distance field flag per level), so the bounds are found by what follows
    them: `bLODsShareStaticLighting` (0 or 1), then eight cooked
    `FPerPlatformFloat` screen sizes (1 and a size each), the first of them
    above 0. Each level is drawn while the mesh covers at least its screen
    size (the share of the screen's height its bounding sphere spans).
    """
    end = min(len(data) - 100, at + window)
    for o in range(at, end + 1):
        share, cooked, first = struct.unpack_from("<IIf", data, o + 28)
        if share > 1 or cooked != 1 or not 0.0 < first <= 16.0:
            continue
        bounds = struct.unpack_from("<7f", data, o)
        if not all(abs(v) < 1e8 for v in bounds) or min(bounds[3:]) < 0:
            continue
        pairs = struct.unpack_from("<" + "If" * 8, data, o + 32)
        if any(pairs[i] != 1 for i in range(0, 16, 2)):
            continue
        return bounds, [pairs[i] for i in range(1, 16, 2)]
    raise MeshError("bounds not found after the last level")


def _material_paths(package: Package4, props: dict, key: str = "StaticMaterials") -> list[str]:
    out = []
    for m in props.get(key) or []:
        ref = m.get("MaterialInterface") if isinstance(m, dict) else None
        out.append(package.object_path(ref.index) if isinstance(ref, ObjectRef) and ref else "")
    return out


def read_static_mesh4(package: Package4, *, all_levels: bool = True, export=None) -> StaticMesh:
    """The static mesh of a package (or its export `export`), every level of detail stored inline."""
    if export is None:
        found = package.exports_of("StaticMesh")
        found = [e for e in found if package.class_name(e) == "StaticMesh"]
        if not found:
            raise MeshError(f"{package.path} holds no static mesh")
        export = found[0]
    props, start = package.properties(export)
    data = package.export_data(export)
    out = StaticMesh(name=export.name)
    out.materials = _material_paths(package, props)  # type: ignore[attr-defined]
    try:
        r = Reader(data, start, package.names)
        r.take("<H")
        if r.u32() != 1:
            raise MeshError("not a cooked mesh")
        r.take("<ii")  # BodySetup, NavCollision
        r.skip(16)
        sockets = r.i32()
        if not 0 <= sockets <= 4096:
            raise MeshError("sockets")
        r.skip(4 * sockets)
        count = r.i32()
        if not 0 < count <= 8:
            raise MeshError(f"{count} levels of detail")
        layout = None
        for level in range(count):
            at = r.at
            lod = None
            last_err: Exception | None = None
            for option in ([layout] if layout else [(f, e, a) for f in (4, 3, 2) for e in (True, False) for a in (False, True)]):
                r.at = at
                try:
                    lod = _lod(r, *option)
                    # The reading must end where the next level, or the bounds, begin.
                    if level + 1 < count:
                        probe = Reader(data, r.at, package.names)
                        probe.take("<H")
                        _sections(probe, option[0])
                    else:
                        bounds, screen = _tail(data, r.at)
                        out.bounds = bounds[:3], bounds[3:6], bounds[6]
                        out.screen_sizes = screen  # type: ignore[attr-defined]
                    layout = option
                    break
                except (MeshError, UE4Error, struct.error, ValueError) as exc:
                    lod, last_err = None, exc
                    continue
            if layout is None:
                raise MeshError(str(last_err))
            if lod is not None:
                out.lods.append(lod)
                if not all_levels:
                    break
        if not out.lods:
            raise MeshError("no level of detail is stored inline")
        return out
    except (MeshError, UE4Error, struct.error, ValueError) as exc:
        lods = scan_lods(data + (package.ubulk or b""))
        if not lods:
            raise MeshError(f"{package.path}: {exc}") from exc
        out.lods = lods if all_levels else lods[:1]
        return out


def read_skeletal_mesh4(package: Package4, export=None) -> StaticMesh:
    """A skeletal mesh's levels of detail in its bind pose, found by their buffers' shape (one section each)."""
    if export is None:
        found = [e for e in package.exports if package.class_name(e) == "SkeletalMesh"]
        if not found:
            raise MeshError(f"{package.path} holds no skeletal mesh")
        export = found[0]
    props, start = package.properties(export)
    data = package.export_data(export)[start:]
    lods = scan_lods(data + (package.ubulk or b""))
    if not lods:
        raise MeshError(f"{package.path}: no vertex buffers found")
    out = StaticMesh(name=export.name, lods=lods)
    out.materials = _material_paths(package, props, "Materials")  # type: ignore[attr-defined]
    return out


def scan_lods(data: bytes) -> list[Lod]:
    """Every (index buffer, position buffer) pair in `data`, in the order stored."""
    out: list[Lod] = []
    at = 0
    last_end = 0
    while True:
        at = data.find(STRIDE_12, at)
        if at < 0 or at + 16 > len(data):
            break
        stride, n, size, count = POSITION_HEAD.unpack_from(data, at)
        end = at + 16 + 12 * n
        if stride == 12 and size == 12 and 3 <= n == count and end <= len(data):
            positions = np.frombuffer(data, dtype="<f4", count=3 * n, offset=at + 16).reshape(-1, 3)
            if np.isfinite(positions).all() and float(np.abs(positions).max()) < 1e8:
                faces = _indices_before(data, last_end, at, n)
                if faces is None:
                    faces = _indices_after(data, end, n)
                if faces is not None:
                    out.append(Lod(positions=positions.astype(np.float32), faces=faces,
                                   sections=[Section(0, 0, len(faces))]))
                    last_end = at = end
                    continue
        at += 1
    return out


def _fits(idx: np.ndarray, vertices: int) -> bool:
    return len(idx) >= 3 and len(idx) % 3 == 0 and int(idx.max()) == vertices - 1


def _indices_before(data: bytes, lo: int, hi: int, vertices: int) -> np.ndarray | None:
    """A skeletal mesh's index container ending right where its position buffer starts:
    `[u8 width][i32 width][i32 count]` + `width * count` bytes, width 2 or 4."""
    for width in (2, 4):
        pat = struct.pack("<i", width)
        at = hi
        while True:
            at = data.rfind(pat, lo, at)
            if at < 0:
                break
            count = struct.unpack_from("<i", data, at + 4)[0] if at + 8 <= hi else -1
            if count > 0 and at + 8 + width * count == hi:
                idx = np.frombuffer(data, dtype="<u2" if width == 2 else "<u4", count=count, offset=at + 8)
                if _fits(idx, vertices):
                    return idx.astype(np.int64).reshape(-1, 3)
    return None


def _indices_after(data: bytes, start: int, vertices: int, window: int = 1 << 26) -> np.ndarray | None:
    """A static mesh's first index buffer after its vertex buffers: `[u32 wide][i32 1][i32 bytes]` + bytes."""
    hi = min(len(data), start + window)
    at = start
    pat = struct.pack("<i", 1)
    while True:
        at = data.find(pat, at, hi)
        if at < 4:
            if at < 0:
                return None
            at += 1
            continue
        wide = struct.unpack_from("<I", data, at - 4)[0]
        count = struct.unpack_from("<i", data, at + 4)[0] if at + 8 <= len(data) else -1
        if wide in (0, 1) and count > 0 and at + 8 + count <= len(data) and count % (4 if wide else 2) == 0:
            idx = np.frombuffer(data, dtype="<u4" if wide else "<u2", count=count // (4 if wide else 2), offset=at + 8)
            if _fits(idx, vertices):
                return idx.astype(np.int64).reshape(-1, 3)
        at += 1


class MeshShelf4:
    """Static and skeletal meshes by object path, each read once."""

    def __init__(self, packages) -> None:
        self.packages = packages
        self._cache: dict[str, StaticMesh | None] = {}
        self.failed: dict[str, str] = {}

    def get(self, path: str, *, skeletal: bool = False) -> StaticMesh | None:
        key = path.lower().split(".", 1)[0]
        if key not in self._cache:
            mesh = None
            package = self.packages.open(key)
            if package is None:
                self.failed[key] = "not found"
            else:
                try:
                    kinds = {package.class_name(e) for e in package.exports}
                    if skeletal or ("SkeletalMesh" in kinds and "StaticMesh" not in kinds):
                        mesh = read_skeletal_mesh4(package)
                    else:
                        mesh = read_static_mesh4(package)
                except (MeshError, UE4Error, struct.error, ValueError) as exc:
                    self.failed[key] = str(exc)
            self._cache[key] = mesh
        return self._cache[key]
