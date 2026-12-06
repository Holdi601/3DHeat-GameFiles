"""
Cooked Unreal Engine 4 packages: the `.uasset` header and the `.uexp` that
holds the exports' data, as a pak (`pak.py`) stores them.

Unreal 4 writes a package in the *legacy* layout that Unreal 5's zen packages
replaced: a summary, a name map, an import map and an export map, then every
export's data - its tagged properties (each with its name, type and size, so
a reader needs no class schema) followed by the class's native data. A cooked
game splits the file in two: the header in `.uasset`, the data in `.uexp`,
where an export's `SerialOffset` counts from the start of the `.uasset` (so
the `.uexp` begins at `TotalHeaderSize`).

Read to the layout of Unreal 4.26 (`FPackageFileSummary`, `FObjectImport`,
`FObjectExport`, `FPropertyTag`); the fields that came and went between
versions are read by the package's own file version, and a package cooked
without one (version 0, "unversioned") is read as 4.26. Unversioned
*properties* (`PKG_UnversionedProperties`) need the game's class schemas and
are refused with `UE4Error`.
"""

from __future__ import annotations

import struct
from dataclasses import dataclass, field

TAG = 0x9E2A83C1
PKG_FILTER_EDITOR_ONLY = 0x80000000
PKG_UNVERSIONED_PROPERTIES = 0x00002000
#: The file version Unreal 4.26 writes (`VER_UE4_AUTOMATIC_VERSION`).
UE4_26 = 522

# File versions the header's fields depend on (EUnrealEngineObjectUE4Version).
VER_WORLD_LEVEL_INFO = 224
VER_CHUNKID_ARRAY = 326
VER_ENGINE_VERSION_OBJECT = 336
VER_LOAD_FOR_EDITOR_GAME = 365
VER_STRING_ASSET_REFERENCES_MAP = 384
VER_ARRAY_PROPERTY_INNER_TAGS = 434
VER_STRUCT_GUID_IN_PROPERTY_TAG = 441
VER_COMPATIBLE_ENGINE_VERSION = 444
VER_SERIALIZE_TEXT_IN_PACKAGES = 459
VER_COOKED_ASSETS_IN_EDITOR_SUPPORT = 485
VER_PROPERTY_TAG_SET_MAP_SUPPORT = 498
VER_PROPERTY_GUID_IN_PROPERTY_TAG = 503
VER_NAME_HASHES_SERIALIZED = 504
VER_PRELOAD_DEPENDENCIES_IN_COOKED_EXPORTS = 507
VER_TEMPLATE_INDEX_IN_COOKED_EXPORTS = 508
VER_ADDED_SEARCHABLE_NAMES = 510
VER_64BIT_EXPORTMAP_SERIALSIZES = 511
VER_PACKAGE_SUMMARY_LOCALIZATION_ID = 516


class UE4Error(Exception):
    """A package this cannot read, and why."""


class Reader:
    """Little-endian reads over bytes, with Unreal's strings and names."""

    def __init__(self, data: bytes, at: int = 0, names: list[str] | None = None) -> None:
        self.data, self.at, self.names = data, at, names or []

    def take(self, fmt: str):
        try:
            values = struct.unpack_from(fmt, self.data, self.at)
        except struct.error as exc:
            raise UE4Error(f"ran past the end at {self.at}") from exc
        self.at += struct.calcsize(fmt)
        return values if len(values) > 1 else values[0]

    def i32(self) -> int:
        return self.take("<i")

    def u32(self) -> int:
        return self.take("<I")

    def i64(self) -> int:
        return self.take("<q")

    def f32(self) -> float:
        return self.take("<f")

    def raw(self, size: int) -> bytes:
        if size < 0 or self.at + size > len(self.data):
            raise UE4Error(f"{size} bytes at {self.at} run past the end ({len(self.data)})")
        out = self.data[self.at : self.at + size]
        self.at += size
        return out

    def skip(self, size: int) -> None:
        self.raw(size)

    def fstring(self) -> str:
        n = self.i32()
        if n == 0:
            return ""
        if n > 0:
            if n > 1 << 20:
                raise UE4Error(f"a string of {n} characters")
            return self.raw(n)[:-1].decode("latin-1")
        n = -n
        if n > 1 << 20:
            raise UE4Error(f"a string of {n} characters")
        return self.raw(2 * n)[:-2].decode("utf-16-le", "replace")

    def fname(self) -> str:
        index, number = self.take("<ii")
        if not 0 <= index < len(self.names):
            raise UE4Error(f"name index {index} outside the name map ({len(self.names)})")
        base = self.names[index]
        return f"{base}_{number - 1}" if number else base

    def guid(self) -> bytes:
        return self.raw(16)

    def bulk(self) -> tuple[int, int, bytes]:
        """`TArray::BulkSerialize`: element size, count, the bytes."""
        size, count = self.take("<ii")
        if size < 0 or count < 0 or self.at + size * count > len(self.data):
            raise UE4Error(f"a buffer of {count} x {size} at {self.at} runs past the end")
        return size, count, self.raw(size * count)


@dataclass
class Import:
    class_package: str
    class_name: str
    outer: int
    name: str


@dataclass
class Export:
    index: int  # 0-based; its package index is index + 1
    class_index: int
    super_index: int
    template_index: int
    outer: int
    name: str
    flags: int
    serial_size: int
    serial_offset: int


@dataclass(frozen=True)
class ObjectRef:
    """An `ObjectProperty`'s value: a package index (> 0 export, < 0 import, 0 none)."""

    index: int

    def __bool__(self) -> bool:
        return self.index != 0


@dataclass
class SoftPath:
    asset: str
    sub: str = ""


@dataclass
class Summary:
    legacy_version: int
    file_version: int
    engine_branch: int  # the summary field after the file version (a branch number, 0 in stock builds)
    custom_versions: dict[bytes, int] = field(default_factory=dict)
    header_size: int = 0
    folder: str = ""
    flags: int = 0
    engine_version: str = ""
    versioned: bool = True
    ue5_version: int = 0


class Package4:
    """One cooked Unreal 4 package: `uasset` header bytes, `uexp` data bytes (or None when they are one file)."""

    def __init__(self, uasset: bytes, uexp: bytes | None = None, path: str = "", ubulk: bytes | None = None) -> None:
        self.path, self.uasset, self.uexp, self.ubulk = path, uasset, uexp, ubulk
        r = Reader(uasset)
        if r.u32() != TAG:
            raise UE4Error(f"{path or 'package'}: not an Unreal package (no file tag)")
        legacy = r.i32()
        if legacy >= 0 or legacy < -8:
            raise UE4Error(f"{path}: legacy file version {legacy} is not Unreal 4")
        if legacy != -4:
            r.i32()  # UE3 version
        ver = r.i32()
        ue5 = r.i32() if legacy <= -8 else 0  # Unreal 5's legacy packages add their own file version
        branch = r.i32()
        s = Summary(legacy, ver or UE4_26, branch, versioned=bool(ver))
        s.ue5_version = ue5
        if legacy <= -2:
            count = r.i32()
            if not 0 <= count <= 4096:
                raise UE4Error(f"{path}: {count} custom versions")
            for _ in range(count):
                key = r.guid()
                s.custom_versions[key] = r.i32()
        v = s.file_version
        s.header_size = r.i32()
        s.folder = r.fstring()
        s.flags = r.u32()
        self.summary = s
        if s.flags & PKG_UNVERSIONED_PROPERTIES:
            raise UE4Error(f"{path}: cooked with unversioned properties (needs the game's class schemas)")
        name_count, name_offset = r.i32(), r.i32()
        if v >= VER_PACKAGE_SUMMARY_LOCALIZATION_ID and not s.flags & PKG_FILTER_EDITOR_ONLY:
            r.fstring()
        if v >= VER_SERIALIZE_TEXT_IN_PACKAGES:
            r.take("<ii")
        export_count, export_offset = r.i32(), r.i32()
        import_count, import_offset = r.i32(), r.i32()
        r.i32()  # depends
        if v >= VER_STRING_ASSET_REFERENCES_MAP:
            r.take("<ii")
        if v >= VER_ADDED_SEARCHABLE_NAMES:
            r.i32()
        r.i32()  # thumbnails
        r.guid()
        generations = r.i32()
        if not 0 <= generations <= 1024:
            raise UE4Error(f"{path}: {generations} generations")
        r.skip(8 * generations)
        if v >= VER_ENGINE_VERSION_OBJECT:
            major, minor, patch, change = r.take("<HHHI")
            branch = r.fstring()
            s.engine_version = f"{major}.{minor}.{patch}-{change}+{branch}"
        if v >= VER_COMPATIBLE_ENGINE_VERSION:
            r.take("<HHHI")
            r.fstring()
        r.u32()  # compression flags
        if r.i32() != 0:
            raise UE4Error(f"{path}: compressed chunks in the package")
        self.counts = (name_count, import_count, export_count)
        for label, count, offset in (("names", name_count, name_offset), ("imports", import_count, import_offset),
                                     ("exports", export_count, export_offset)):
            if count < 0 or count > 2_000_000 or (count and not 0 < offset < len(uasset)):
                raise UE4Error(f"{path}: {label} map of {count} at {offset}")

        r.at = name_offset
        self.names: list[str] = []
        for _ in range(name_count):
            self.names.append(r.fstring())
            if v >= VER_NAME_HASHES_SERIALIZED:
                r.skip(4)
        r.names = self.names

        r.at = import_offset
        self.imports: list[Import] = []
        for _ in range(import_count):
            cp, cn = r.fname(), r.fname()
            outer = r.i32()
            self.imports.append(Import(cp, cn, outer, r.fname()))

        r.at = export_offset
        self.exports: list[Export] = []
        for i in range(export_count):
            cls, sup = r.i32(), r.i32()
            tpl = r.i32() if v >= VER_TEMPLATE_INDEX_IN_COOKED_EXPORTS else 0
            outer = r.i32()
            name = r.fname()
            flags = r.u32()
            if v >= VER_64BIT_EXPORTMAP_SERIALSIZES:
                size, offset = r.take("<qq")
            else:
                size, offset = r.take("<ii")
            r.skip(12)  # forced export, not for client, not for server
            r.guid()
            r.u32()  # package flags
            if v >= VER_LOAD_FOR_EDITOR_GAME:
                r.i32()
            if v >= VER_COOKED_ASSETS_IN_EDITOR_SUPPORT:
                r.i32()
            if v >= VER_PRELOAD_DEPENDENCIES_IN_COOKED_EXPORTS:
                r.skip(20)
            self.exports.append(Export(i, cls, sup, tpl, outer, name, flags, size, offset))

    # ------------------------------------------------------------------ objects

    @property
    def version(self) -> int:
        return self.summary.file_version

    def export_data(self, export: Export) -> bytes:
        off = export.serial_offset
        if self.uexp is not None and off >= self.summary.header_size:
            off -= self.summary.header_size
            blob = self.uexp
        else:
            blob = self.uasset
        if off < 0 or off + export.serial_size > len(blob):
            raise UE4Error(f"{self.path}: export {export.name} runs past its file")
        return blob[off : off + export.serial_size]

    def reader(self, export: Export) -> Reader:
        return Reader(self.export_data(export), 0, self.names)

    def ref(self, index: int) -> Import | Export | None:
        if index > 0 and index <= len(self.exports):
            return self.exports[index - 1]
        if index < 0 and -index <= len(self.imports):
            return self.imports[-index - 1]
        return None

    def class_name(self, export: Export) -> str:
        """The export's class: `StaticMesh`, `StaticMeshComponent`, a blueprint's `..._C`."""
        target = self.ref(export.class_index)
        if isinstance(target, Import):
            return target.name
        if isinstance(target, Export):
            return target.name
        return "Class"

    def object_path(self, index: int) -> str:
        """An import's or export's full path: `/Game/Cars/X/Body.Body`, `/Script/Engine.StaticMesh`."""
        chain: list[str] = []
        while index and len(chain) < 64:
            target = self.ref(index)
            if target is None:
                break
            chain.append(target.name)
            index = target.outer
        if not chain:
            return ""
        chain.reverse()
        if not chain[0].startswith("/"):
            chain.insert(0, self.package_name)  # an export's outermost is this package
        if len(chain) == 1:
            return chain[0]
        return chain[0] + "." + chain[1] + "".join(":" + c for c in chain[2:])

    @property
    def package_name(self) -> str:
        """`/Game/...` from the path in the pak (`<Project>/Content/X/Y.uasset` -> `/Game/X/Y`)."""
        p = self.path.replace("\\", "/")
        low = p.lower()
        if "/content/" in low:
            cut = low.index("/content/")
            p = _root(p[:cut]) + p[cut + 9 :]
        return p.rsplit(".", 1)[0]

    def outer_export(self, export: Export) -> Export | None:
        target = self.ref(export.outer)
        return target if isinstance(target, Export) else None

    def exports_of(self, *suffixes: str) -> list[Export]:
        return [e for e in self.exports if self.class_name(e).endswith(suffixes)]

    def properties(self, export: Export) -> tuple[dict, int]:
        """The export's tagged properties and where its native data starts (after the GUID flag)."""
        r = self.reader(export)
        props = read_tags(r, self.version)
        if r.at + 4 <= len(r.data):
            has_guid = r.u32()
            if has_guid == 1:
                r.skip(16)
            elif has_guid != 0:
                r.at -= 4
        return props, r.at


# ------------------------------------------------------------------ tagged properties

NATIVE_STRUCTS = {
    "Vector": "<3f", "Rotator": "<3f", "Vector2D": "<2f", "Vector4": "<4f", "Quat": "<4f", "Plane": "<4f",
    "LinearColor": "<4f", "Color": "<4B", "IntPoint": "<2i", "IntVector": "<3i", "Matrix": "<16f",
    "Box": "<6fB", "Box2D": "<4fB", "DateTime": "<q", "Timespan": "<q", "FrameNumber": "<i",
    "PerPlatformFloat": "<If", "PerPlatformInt": "<Ii", "PerPlatformBool": "<II", "Guid": "<16s",
    "Vector_NetQuantize": "<3f", "Vector_NetQuantize10": "<3f", "Vector_NetQuantize100": "<3f",
    "Vector_NetQuantizeNormal": "<3f",
}


@dataclass
class Tag:
    name: str
    type: str
    size: int
    index: int
    struct: str = ""
    inner: str = ""
    value_type: str = ""
    enum: str = ""
    bool_value: bool = False


def read_tag(r: Reader, version: int = UE4_26) -> Tag | None:
    name = r.fname()
    if name == "None":
        return None
    kind = r.fname()
    size, index = r.i32(), r.i32()
    t = Tag(name, kind, size, index)
    if kind == "StructProperty":
        t.struct = r.fname()
        if version >= VER_STRUCT_GUID_IN_PROPERTY_TAG:
            r.skip(16)
    elif kind == "BoolProperty":
        t.bool_value = bool(r.take("<B"))
    elif kind in ("ByteProperty", "EnumProperty"):
        t.enum = r.fname()
    elif kind == "ArrayProperty":
        if version >= VER_ARRAY_PROPERTY_INNER_TAGS:
            t.inner = r.fname()
    elif kind == "SetProperty":
        if version >= VER_PROPERTY_TAG_SET_MAP_SUPPORT:
            t.inner = r.fname()
    elif kind == "MapProperty":
        if version >= VER_PROPERTY_TAG_SET_MAP_SUPPORT:
            t.inner, t.value_type = r.fname(), r.fname()
    if version >= VER_PROPERTY_GUID_IN_PROPERTY_TAG:
        if r.take("<B"):
            r.skip(16)
    if size < 0 or r.at + size > len(r.data):
        raise UE4Error(f"property {name} of {size} bytes runs past the end")
    return t


def read_tags(r: Reader, version: int = UE4_26, end: int | None = None) -> dict:
    """Tagged properties up to `None`: name -> value (a static array's later elements as `name[i]`)."""
    out: dict = {}
    end = len(r.data) if end is None else end
    while r.at < end:
        t = read_tag(r, version)
        if t is None:
            break
        start = r.at
        try:
            value = _value(r, t, version)
        except (UE4Error, struct.error, UnicodeDecodeError):
            value = None
        r.at = start + t.size
        out[t.name if t.index == 0 else f"{t.name}[{t.index}]"] = value
    return out


def _native(r: Reader, struct_name: str, size: int | None, version: int):
    fmt = NATIVE_STRUCTS.get(struct_name)
    if fmt is not None:
        return r.take(fmt)
    if struct_name in ("SoftObjectPath", "SoftClassPath", "StringAssetReference"):
        return SoftPath(r.fname(), r.fstring())
    end = r.at + size if size is not None else len(r.data)
    return read_tags(r, version, end)


def _scalar(r: Reader, kind: str, version: int, *, enum: str = "", size: int | None = None):
    if kind == "IntProperty":
        return r.i32()
    if kind == "UInt32Property":
        return r.u32()
    if kind == "Int64Property":
        return r.i64()
    if kind == "UInt64Property":
        return r.take("<Q")
    if kind == "Int16Property":
        return r.take("<h")
    if kind == "UInt16Property":
        return r.take("<H")
    if kind == "Int8Property":
        return r.take("<b")
    if kind == "FloatProperty":
        return r.f32()
    if kind == "DoubleProperty":
        return r.take("<d")
    if kind in ("ObjectProperty", "ClassProperty", "WeakObjectProperty", "LazyObjectProperty", "InterfaceProperty"):
        return ObjectRef(r.i32())
    if kind == "SoftObjectProperty" or kind == "SoftClassProperty":
        return SoftPath(r.fname(), r.fstring())
    if kind == "NameProperty":
        return r.fname()
    if kind == "StrProperty":
        return r.fstring()
    if kind == "EnumProperty":
        return r.fname()
    if kind == "ByteProperty":
        if (size is not None and size == 1) or (size is None and enum in ("", "None")):
            return r.take("<B")
        return r.fname()
    if kind == "BoolProperty":
        return bool(r.take("<B"))
    raise UE4Error(f"no reader for {kind}")


def _value(r: Reader, t: Tag, version: int):
    if t.type == "BoolProperty":
        return t.bool_value
    if t.type == "StructProperty":
        return _native(r, t.struct, t.size, version)
    if t.type == "ArrayProperty":
        end = r.at + t.size
        count = r.i32()
        if not 0 <= count <= t.size:
            raise UE4Error(f"array {t.name} of {count}")
        if t.inner == "StructProperty":
            inner = read_tag(r, version)
            if inner is None:
                return []
            return [_native(r, inner.struct, None, version) if inner.struct in NATIVE_STRUCTS or inner.struct.startswith("Soft")
                    else read_tags(r, version, end) for _ in range(count)]
        if t.inner == "ByteProperty":
            each = (t.size - 4) // count if count else 1
            if each == 1:
                return list(r.raw(count))
            return [r.fname() for _ in range(count)]
        if t.inner == "BoolProperty":
            return [bool(b) for b in r.raw(count)]
        return [_scalar(r, t.inner, version) for _ in range(count)]
    if t.type in ("MapProperty", "SetProperty", "TextProperty", "MulticastDelegateProperty", "DelegateProperty",
                  "MulticastInlineDelegateProperty", "MulticastSparseDelegateProperty", "FieldPathProperty"):
        return r.raw(t.size)
    return _scalar(r, t.type, version, enum=t.enum, size=t.size)


# ------------------------------------------------------------------ packages in a pak


class Packages4:
    """Unreal 4 packages out of one or more paks, by `/Game/...` name or by the path in the pak."""

    def __init__(self, archives) -> None:
        self.archives = list(archives)
        self._where: dict[str, tuple[object, str]] = {}
        self._mounts: list[str] = []
        for archive in self.archives:
            for p in archive.list():
                low = p.lower()
                if low.endswith((".uasset", ".umap")):
                    self._where[_package_key(p)] = (archive, p)

    def names(self) -> list[str]:
        """Every package's pak path (`AC2/Content/...uasset`)."""
        return sorted(_clean(p) for _a, p in self._where.values())

    def find(self, name: str) -> tuple[object, str] | None:
        key = name.lower().replace("\\", "/")
        if key in self._where:
            return self._where[key]
        return self._where.get(_package_key(key))

    def open(self, name: str) -> Package4 | None:
        hit = self.find(name)
        if hit is None:
            return None
        archive, path = hit
        base = path.rsplit(".", 1)[0]
        uasset = archive.read(path)
        uexp = archive.read(base + ".uexp") if (base + ".uexp") in archive else None
        ubulk = archive.read(base + ".ubulk") if (base + ".ubulk") in archive else None
        return Package4(uasset, uexp, path, ubulk)


def _root(head: str) -> str:
    """The mount root of a pak folder: `AC2` -> `/Game/`, `Engine` -> `/Engine/`, `.../Plugins/X` -> `/X/`."""
    parts = _clean(head).split("/")
    if "plugins" in (x.lower() for x in parts):
        return "/" + parts[-1] + "/"
    if parts and parts[0].lower() == "engine":
        return "/Engine/"
    return "/Game/"


def _clean(path: str) -> str:
    """A pak path without its mount point's `../../../`."""
    p = path.replace("\\", "/")
    while p.startswith("../"):
        p = p[3:]
    return p


def _package_key(path: str) -> str:
    """`AC2/Content/Cars/X.uasset`, `/Game/Cars/X`, `/Game/Cars/X.X` -> `/game/cars/x`."""
    p = _clean(path).lower()
    if p.startswith("/game/") or (p.startswith("/") and "/content/" not in p):
        p = p.split(".", 1)[0] if "." in p.rsplit("/", 1)[-1] else p
        return p
    if "/content/" in p:
        head, rest = p.split("/content/", 1)
        p = _root(head).lower() + rest
    return p.rsplit(".", 1)[0]
