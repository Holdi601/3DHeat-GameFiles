"""
Unreal 4.26 cooked packages small enough to build in a test: a `.uasset`
header and its `.uexp`, tagged properties, a static mesh's render data, a
skeletal mesh's buffers, a level with placed and instanced meshes.

Written field by field in the order Unreal 4.26 cooks them (see `unreal4.py`,
`unreal4mesh.py`), so the tests hold the readers to the format.
"""

from __future__ import annotations

import struct

import numpy as np

TAG = 0x9E2A83C1


def fstring(text: str) -> bytes:
    if not text:
        return struct.pack("<i", 0)
    raw = text.encode("latin-1") + b"\0"
    return struct.pack("<i", len(raw)) + raw


class Builder:
    """A package: names, imports, exports with their data, written as `.uasset` + `.uexp`."""

    def __init__(self, version: int = 522) -> None:
        self.version = version
        self.names: list[str] = []
        self.imports: list[tuple] = []
        self.exports: list[dict] = []
        self.name("None")

    def name(self, text: str) -> int:
        if text not in self.names:
            self.names.append(text)
        return self.names.index(text)

    def fname(self, text: str) -> bytes:
        return struct.pack("<ii", self.name(text), 0)

    def import_(self, class_package: str, class_name: str, outer: int, name: str) -> int:
        self.imports.append((class_package, class_name, outer, name))
        for t in (class_package, class_name, name):
            self.name(t)
        return -len(self.imports)

    def script_class(self, name: str, module: str = "/Script/Engine") -> int:
        pkg = next((-i - 1 for i, im in enumerate(self.imports) if im[3] == module and im[1] == "Package"), None)
        if pkg is None:
            pkg = self.import_("/Script/CoreUObject", "Package", 0, module)
        return self.import_("/Script/CoreUObject", "Class", pkg, name)

    def object_import(self, package: str, name: str, cls: str = "StaticMesh") -> int:
        pkg = self.import_("/Script/CoreUObject", "Package", 0, package)
        return self.import_("/Script/Engine", cls, pkg, name)

    def export(self, cls: int, name: str, data: bytes = b"", outer: int = 0, template: int = 0) -> int:
        self.name(name)
        self.exports.append({"class": cls, "name": name, "outer": outer, "template": template, "data": data})
        return len(self.exports)

    def set_data(self, index: int, data: bytes) -> None:
        self.exports[index - 1]["data"] = data

    # ------------------------------------------------------------- properties

    def tag(self, name: str, kind: str, value: bytes, *, struct_name: str = "", inner: str = "", enum: str = "",
            index: int = 0, bool_value: int = 0) -> bytes:
        out = self.fname(name) + self.fname(kind) + struct.pack("<ii", len(value), index)
        if kind == "StructProperty":
            out += self.fname(struct_name) + bytes(16)
        elif kind == "BoolProperty":
            out += bytes([bool_value])
        elif kind in ("ByteProperty", "EnumProperty"):
            out += self.fname(enum or "None")
        elif kind == "ArrayProperty":
            out += self.fname(inner)
        out += b"\0"  # no property GUID
        return out + value

    def none(self) -> bytes:
        return self.fname("None")

    def vector(self, name: str, v) -> bytes:
        return self.tag(name, "StructProperty", struct.pack("<3f", *v), struct_name="Vector")

    def rotator(self, name: str, v) -> bytes:
        return self.tag(name, "StructProperty", struct.pack("<3f", *v), struct_name="Rotator")

    def obj(self, name: str, index: int) -> bytes:
        return self.tag(name, "ObjectProperty", struct.pack("<i", index))

    def struct_array(self, name: str, struct_name: str, elements: list[bytes]) -> bytes:
        body = b"".join(elements)
        inner = self.fname(name) + self.fname("StructProperty") + struct.pack("<ii", len(body), 0)
        inner += self.fname(struct_name) + bytes(16) + b"\0"
        return self.tag(name, "ArrayProperty", struct.pack("<i", len(elements)) + inner + body, inner="StructProperty")

    def obj_array(self, name: str, refs: list[int]) -> bytes:
        return self.tag(name, "ArrayProperty", struct.pack("<i", len(refs)) + b"".join(struct.pack("<i", r) for r in refs),
                        inner="ObjectProperty")

    def soft(self, name: str, path: str) -> bytes:
        return self.tag(name, "SoftObjectProperty", self.fname(path) + fstring(""))

    # ------------------------------------------------------------- the files

    def build(self, *, split: bool = True, unversioned: bool = False) -> tuple[bytes, bytes | None]:
        v = 0 if unversioned else self.version
        names = b"".join(fstring(n) + b"\0\0\0\0" for n in self.names)
        imports = b"".join(self.fname(cp) + self.fname(cn) + struct.pack("<i", outer) + self.fname(n)
                           for cp, cn, outer, n in self.imports)
        # names may have grown while writing imports
        names = b"".join(fstring(n) + b"\0\0\0\0" for n in self.names)

        def summary(header_size: int, name_off: int, imp_off: int, exp_off: int) -> bytes:
            s = struct.pack("<Iiiii", TAG, -7, 864, v, 0)
            s += struct.pack("<i", 0)  # custom versions
            s += struct.pack("<i", header_size) + fstring("None") + struct.pack("<I", 0x80000000)
            s += struct.pack("<ii", len(self.names), name_off)
            s += struct.pack("<ii", 0, 0)  # gatherable text
            s += struct.pack("<ii", len(self.exports), exp_off)
            s += struct.pack("<ii", len(self.imports), imp_off)
            s += struct.pack("<i", 0)  # depends
            s += struct.pack("<ii", 0, 0)  # soft package references
            s += struct.pack("<i", 0)  # searchable names
            s += struct.pack("<i", 0)  # thumbnails
            s += bytes(16)
            s += struct.pack("<i", 1) + struct.pack("<ii", len(self.exports), len(self.names))
            s += struct.pack("<HHHI", 4, 26, 2, 0) + fstring("++UE4+Release-4.26")
            s += struct.pack("<HHHI", 4, 26, 0, 0) + fstring("++UE4+Release-4.26")
            s += struct.pack("<Ii", 0, 0)  # compression flags, chunks
            s += struct.pack("<I", 0) + struct.pack("<i", 0)  # package source, additional packages
            s += struct.pack("<i", 0) + struct.pack("<q", 0) + struct.pack("<i", 0)  # asset registry, bulk start, world tile
            s += struct.pack("<i", 0)  # chunk ids
            s += struct.pack("<ii", 0, 0)  # preload dependencies
            return s

        export_size = 104
        head = summary(0, 0, 0, 0)
        name_off = len(head)
        imp_off = name_off + len(names)
        exp_off = imp_off + len(imports)
        header_size = exp_off + export_size * len(self.exports)
        head = summary(header_size, name_off, imp_off, exp_off)
        assert len(head) == name_off
        data = bytearray()
        table = bytearray()
        for e in self.exports:
            offset = header_size + len(data)
            table += struct.pack("<iiii", e["class"], 0, e["template"], e["outer"]) + self.fname(e["name"])
            table += struct.pack("<Iqq", 0, len(e["data"]), offset) + struct.pack("<iii", 0, 0, 0) + bytes(16)
            table += struct.pack("<Iii", 0, 0, 1) + struct.pack("<5i", -1, 0, 0, 0, 0)
            data += e["data"]
        uasset = head + names + imports + bytes(table)
        assert len(uasset) == header_size
        if split:
            return uasset, bytes(data) + struct.pack("<I", TAG)
        return uasset + bytes(data), None


# ------------------------------------------------------------- mesh render data


def bulk(size: int, raw: bytes) -> bytes:
    return struct.pack("<ii", size, len(raw) // size if size else 0) + raw


def index_buffer(indices, wide: bool = False, expand: bool = True) -> bytes:
    raw = np.asarray(indices, dtype="<u4" if wide else "<u2").tobytes()
    out = struct.pack("<I", 1 if wide else 0) + bulk(1, raw)
    return out + (struct.pack("<I", 0) if expand else b"")


def static_lod(positions, faces, sections, *, uv_channels: int = 1, expand: bool = True) -> bytes:
    positions = np.asarray(positions, dtype="<f4")
    n = len(positions)
    out = struct.pack("<H", 0) + struct.pack("<i", len(sections))
    for mat, first, tris in sections:
        out += struct.pack("<iIIII", mat, first, tris, 0, n - 1) + struct.pack("<4I", 1, 1, 0, 1)
    out += struct.pack("<f", 0.0) + struct.pack("<II", 0, 1)
    out += struct.pack("<H", 0)  # buffer strip flags: nothing stripped
    out += struct.pack("<II", 12, n) + bulk(12, positions.tobytes())
    out += struct.pack("<H", 0) + struct.pack("<IIII", uv_channels, n, 1, 0)
    out += bulk(8, bytes(8 * n))  # tangents
    uvs = np.zeros((n, uv_channels, 2), dtype="<f4")
    uvs[:, 0, :] = positions[:, :2] / 100.0
    out += bulk(8, uvs.tobytes())
    out += struct.pack("<H", 0) + struct.pack("<II", 4, 0)  # no colours
    flat = np.asarray(faces).reshape(-1)
    out += index_buffer(flat, expand=expand)  # index
    out += index_buffer(flat[::-1], expand=expand)  # reversed
    out += index_buffer(flat, expand=expand)  # depth only
    out += index_buffer(flat[::-1], expand=expand)  # reversed depth only
    for _ in range(len(sections) + 1):
        out += struct.pack("<i", 1) + struct.pack("<f", 1.0) + struct.pack("<i", 1) + struct.pack("<i", 0) + struct.pack("<f", 1.0)
    out += struct.pack("<III", 0, 0, 0)
    return out


def static_mesh_package(b: Builder, name: str, lods, materials: list[int], *, expand: bool = True,
                        between: bytes | None = None, screens=None) -> None:
    """
    `lods`: [(positions, faces, sections)]; materials: package indices of the material imports.
    `between`: the bytes 4.2x writes between the last level and the bounds (default the inlined level
    count); `screens`: the eight screen sizes (default 1.0 each).
    """
    cls = b.script_class("StaticMesh")
    elements = [b.obj("MaterialInterface", m) + b.tag("MaterialSlotName", "NameProperty", b.fname(f"slot{i}")) + b.none()
                for i, m in enumerate(materials)]
    props = b.struct_array("StaticMaterials", "StaticMaterial", elements) + b.none()
    native = struct.pack("<I", 0)  # no GUID
    native += struct.pack("<H", 0) + struct.pack("<I", 1) + struct.pack("<ii", 0, 0) + bytes(16) + struct.pack("<i", 0)
    native += struct.pack("<i", len(lods))
    for positions, faces, sections in lods:
        native += static_lod(positions, faces, sections, expand=expand)
    allp = np.concatenate([np.asarray(p, dtype=np.float32) for p, _f, _s in lods])
    lo, hi = allp.min(0), allp.max(0)
    native += (struct.pack("<B", len(lods)) if between is None else between)
    native += struct.pack("<7f", *((lo + hi) / 2), *((hi - lo) / 2), float(np.linalg.norm(hi - lo) / 2))
    native += struct.pack("<I", 0)
    for v in (screens or [1.0] * 8):
        native += struct.pack("<If", 1, v)
    native += bytes(32)  # whatever follows (speedtree flag, occluder data ...)
    b.export(cls, name, props + native)


def skeletal_mesh_package(b: Builder, name: str, lods, materials: list[int]) -> None:
    """A skeletal mesh whose LODs are stored as index container + vertex buffers, between other data."""
    cls = b.script_class("SkeletalMesh")
    elements = [b.obj("MaterialInterface", m) + b.none() for m in materials]
    props = b.struct_array("Materials", "SkeletalMaterial", elements) + b.none()
    native = struct.pack("<I", 0) + struct.pack("<H", 0) + bytes(40) + struct.pack("<i", len(lods))
    for positions, faces in lods:
        positions = np.asarray(positions, dtype="<f4")
        flat = np.asarray(faces, dtype="<u2").reshape(-1)
        native += struct.pack("<H", 0) + bytes(23)  # sections and bone lists, not read
        native += struct.pack("<B", 2) + bulk(2, flat.tobytes())
        native += struct.pack("<II", 12, len(positions)) + bulk(12, positions.tobytes())
        native += struct.pack("<H", 0) + struct.pack("<IIII", 1, len(positions), 0, 0) + bulk(8, bytes(8 * len(positions)))
        native += bulk(4, bytes(4 * len(positions)))
        native += bytes(17)
    b.export(cls, name, props + native)


def box(size=100.0):
    s = size / 2
    p = [(x, y, z) for x in (-s, s) for y in (-s, s) for z in (-s, s)]
    f = [(0, 1, 3), (0, 3, 2), (4, 6, 7), (4, 7, 5), (0, 4, 5), (0, 5, 1), (2, 3, 7), (2, 7, 6), (0, 2, 6), (0, 6, 4),
         (1, 5, 7), (1, 7, 3)]
    return np.array(p, dtype=np.float32), np.array(f)


# ------------------------------------------------------------------ textures


def texture_package(b: Builder, name: str, width: int, height: int, levels: list[bytes], *, in_ubulk: int = 1,
                    header_size_hint: int = 0) -> bytes:
    """
    A cooked 4.26 `Texture2D` of DXT1 levels: the first `in_ubulk` levels in the `.ubulk` (returned),
    the rest inline in the export, the way the cook splits large and small levels.
    """
    cls = b.script_class("Texture2D")
    props = b.tag("ImportedSize", "StructProperty", struct.pack("<ii", width, height), struct_name="IntPoint") + b.none()
    native = struct.pack("<I", 0)  # no GUID
    native += struct.pack("<HH", 1, 1) + struct.pack("<I", 1)  # strip flags x2, cooked
    native += b.fname("PF_DXT1") + struct.pack("<q", 0)  # format name, skip offset
    native += struct.pack("<iii", width, height, 1) + fstring("PF_DXT1") + struct.pack("<ii", 0, len(levels))
    ubulk = bytearray()
    w, h = width, height
    for i, raw in enumerate(levels):
        if i < in_ubulk:
            native += struct.pack("<II", 1, 0x10501) + struct.pack("<iiq", len(raw), len(raw), len(ubulk))
            ubulk += raw
        else:
            native += struct.pack("<II", 1, 0x48) + struct.pack("<iiq", len(raw), len(raw), 0) + raw
        native += struct.pack("<iii", w, h, 1)
        w, h = max(1, w // 2), max(1, h // 2)
    native += struct.pack("<I", 0)  # not virtual
    native += b.fname("None")
    b.export(cls, name, props + native)
    return bytes(ubulk)
