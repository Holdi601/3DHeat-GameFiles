"""
Cooked Unreal 4 levels (`.umap`, read by `unreal4.py`): every static mesh the
level places, with its world transform, and the sub-levels it streams in.

A level's actors and their components are exports of the map package. A mesh
is placed by a `StaticMeshComponent` (or a subclass: instanced, hierarchical
instanced, foliage, spline mesh); its transform is its `RelativeLocation`,
`RelativeRotation` and `RelativeScale3D` under its `AttachParent`, up to the
actor's root. Instanced components add one transform per instance, stored
after their properties as `PerInstanceSMData` (a 4x4 matrix each). Cooked
levels write only what differs from an object's archetype, so a property a
component leaves out (the mesh of a blueprint's component, typically) is
read from its template - the export its `TemplateIndex` names, in this or
another package.

Matrices are row vectors (`v' = v @ M`), Unreal centimetres, Z up, as
Unreal keeps them.
"""

from __future__ import annotations

import math
import struct
from dataclasses import dataclass, field

import numpy as np

from .unreal4 import Export, ObjectRef, Package4, SoftPath, UE4Error
from .unrealmath import rotator_matrix

MESH_COMPONENTS = ("StaticMeshComponent",)
STREAMING = ("LevelStreamingDynamic", "LevelStreamingAlwaysLoaded", "LevelStreamingKismet", "LevelStreamingPersistent")


@dataclass
class Placement:
    mesh: str  # object path of the static mesh
    matrix: np.ndarray  # 4x4 row-vector, cm
    component: str  # the component's class
    actor: str
    materials: list[str] = field(default_factory=list)  # per-slot overrides ('' = the mesh's own)
    instances: np.ndarray | None = None  # (n, 4, 4) world matrices for instanced components
    visible: bool = True
    spline: dict | None = None  # SplineMeshComponent parameters


@dataclass
class SubLevel:
    path: str
    matrix: np.ndarray


@dataclass
class Level:
    name: str
    placements: list[Placement] = field(default_factory=list)
    sublevels: list[SubLevel] = field(default_factory=list)
    skipped: dict[str, int] = field(default_factory=dict)


def trs_matrix(location=(0, 0, 0), rotation=(0, 0, 0), scale=(1, 1, 1)) -> np.ndarray:
    """`FTransform` of a rotator (pitch, yaw, roll in degrees) as a 4x4 row-vector matrix."""
    m = np.eye(4)
    m[:3, :3] = np.diag(scale) @ rotator_matrix(*rotation)
    m[3, :3] = location
    return m


def quat_matrix(q, translation=(0, 0, 0), scale=(1, 1, 1)) -> np.ndarray:
    """`FTransform` with an `FQuat` (x, y, z, w) rotation, as `FQuat::ToMatrix` gives it."""
    x, y, z, w = q
    n = math.sqrt(x * x + y * y + z * z + w * w) or 1.0
    x, y, z, w = x / n, y / n, z / n, w / n
    r = np.array([
        [1 - 2 * (y * y + z * z), 2 * (x * y + w * z), 2 * (x * z - w * y)],
        [2 * (x * y - w * z), 1 - 2 * (x * x + z * z), 2 * (y * z + w * x)],
        [2 * (x * z + w * y), 2 * (y * z - w * x), 1 - 2 * (x * x + y * y)],
    ])
    m = np.eye(4)
    m[:3, :3] = np.diag(scale) @ r
    m[3, :3] = translation
    return m


def transform_value(t: dict | None) -> np.ndarray:
    """A tagged `Transform` struct (Rotation, Translation, Scale3D) as a matrix."""
    if not isinstance(t, dict):
        return np.eye(4)
    return quat_matrix(t.get("Rotation") or (0, 0, 0, 1), t.get("Translation") or (0, 0, 0), t.get("Scale3D") or (1, 1, 1))


class Resolved(str):
    """An object reference inherited from a template in another package, as the path it names there."""


def _resolve_refs(package: Package4, value):
    """Object references of a template's properties as paths, so they keep meaning outside its package."""
    if isinstance(value, ObjectRef):
        return Resolved(package.object_path(value.index)) if value else value
    if isinstance(value, list):
        return [_resolve_refs(package, v) for v in value]
    return value


def ref_path(package: Package4, value) -> str:
    """The path an object property names: its own package's reference, or one inherited from a template."""
    if isinstance(value, Resolved):
        return str(value)
    if isinstance(value, ObjectRef) and value:
        return package.object_path(value.index)
    return ""


class Templates:
    """Archetype properties, by object path, across packages (each package opened once)."""

    def __init__(self, packages=None) -> None:
        self.packages = packages
        self._open: dict[str, Package4 | None] = {}
        self._props: dict[str, dict] = {}

    def package(self, name: str) -> Package4 | None:
        key = name.lower()
        if key not in self._open:
            try:
                self._open[key] = self.packages.open(name) if self.packages is not None else None
            except (UE4Error, OSError, KeyError, ValueError):
                self._open[key] = None
        return self._open[key]

    def props_of(self, package: Package4, export: Export, depth: int = 0) -> dict:
        """The export's properties over its template's (and its template's, ...)."""
        key = f"{package.path}|{export.index}"
        if key in self._props:
            return self._props[key]
        try:
            own, _ = package.properties(export)
        except (UE4Error, struct.error, ValueError):
            own = {}
        base: dict = {}
        if depth < 6 and export.template_index:
            found = self.resolve(package, export.template_index)
            if found is not None:
                base = self.props_of(found[0], found[1], depth + 1)
                if found[0] is not package:
                    base = {k: _resolve_refs(found[0], v) for k, v in base.items()}
        merged = {**base, **own}
        self._props[key] = merged
        return merged

    def resolve(self, package: Package4, index: int) -> tuple[Package4, Export] | None:
        target = package.ref(index)
        if isinstance(target, Export):
            return package, target
        if target is None or self.packages is None:
            return None
        path = package.object_path(index)  # /Game/X/BP.BP_C:Comp_GEN_VARIABLE or /Game/X/BP.Default__BP_C:Comp
        if path.startswith("/Script/") or not path.startswith("/"):
            return None
        pkg_name, _, inner = path.partition(".")
        other = self.package(pkg_name)
        if other is None:
            return None
        want = inner.replace(":", ".").split(".")
        for e in other.exports:
            chain = []
            cur: Export | None = e
            while cur is not None and len(chain) < 16:
                chain.append(cur.name)
                cur = other.outer_export(cur)
            if chain[::-1] == want:
                return other, e
        return None


def _vec(v, default):
    return tuple(v) if isinstance(v, (tuple, list)) and len(v) >= 3 else default


def _instances(data: bytes, start: int) -> np.ndarray | None:
    """`PerInstanceSMData`: the first `[i32 64][i32 n]` + n matrices after `start` that are affine."""
    at = start
    pat = struct.pack("<i", 64)
    while True:
        at = data.find(pat, at)
        if at < 0 or at + 8 > len(data):
            return None
        n = struct.unpack_from("<i", data, at + 4)[0]
        if 0 < n and at + 8 + 64 * n <= len(data):
            m = np.frombuffer(data, dtype="<f4", count=16 * n, offset=at + 8).reshape(n, 4, 4).astype(np.float64)
            col = m[:, :, 3]
            if np.isfinite(m).all() and np.allclose(col[:, :3], 0, atol=1e-4) and np.allclose(col[:, 3], 1, atol=1e-4):
                return m
        elif n == 0 and at + 8 <= len(data):
            # An empty instance array is a real answer only right after the properties.
            if at - start <= 16:
                return np.zeros((0, 4, 4))
        at += 1


def read_level(package: Package4, packages=None, templates: Templates | None = None) -> Level:
    """The meshes a map package places and the sub-levels it streams, in the map's world frame."""
    templates = templates or Templates(packages)
    level = Level(name=package.package_name)
    props: dict[int, dict] = {}
    by_index = {e.index + 1: e for e in package.exports}

    def p(e: Export) -> dict:
        if e.index not in props:
            props[e.index] = templates.props_of(package, e)
        return props[e.index]

    world: dict[int, np.ndarray] = {}

    def world_of(e: Export, depth: int = 0) -> np.ndarray:
        if e.index in world:
            return world[e.index]
        q = p(e)
        local = trs_matrix(_vec(q.get("RelativeLocation"), (0, 0, 0)), _vec(q.get("RelativeRotation"), (0, 0, 0)),
                           _vec(q.get("RelativeScale3D"), (1, 1, 1)))
        parent = q.get("AttachParent")
        m = local
        if isinstance(parent, ObjectRef) and parent.index in by_index and depth < 32:
            m = local @ world_of(by_index[parent.index], depth + 1)
        world[e.index] = m
        return m

    for e in package.exports:
        cls = package.class_name(e)
        if cls in STREAMING:
            q = p(e)
            asset = q.get("WorldAsset")
            if isinstance(asset, SoftPath) and asset.asset:
                level.sublevels.append(SubLevel(asset.asset.split(".", 1)[0], transform_value(q.get("LevelTransform"))))
            continue
        if not cls.endswith(MESH_COMPONENTS):
            continue
        q = p(e)
        mesh = q.get("StaticMesh")
        if not ref_path(package, mesh):
            level.skipped["no mesh"] = level.skipped.get("no mesh", 0) + 1
            continue
        owner = package.outer_export(e)
        mats = []
        for ref in q.get("OverrideMaterials") or []:
            mats.append(ref_path(package, ref))
        visible = bool(q.get("bVisible", True)) and not bool(q.get("bHiddenInGame", False))
        pl = Placement(mesh=ref_path(package, mesh), matrix=world_of(e), component=cls,
                       actor=owner.name if owner else "", materials=mats, visible=visible)
        if "Instanced" in cls:
            _props, start = package.properties(e)
            inst = _instances(package.export_data(e), start)
            if inst is None:
                level.skipped["instances unread"] = level.skipped.get("instances unread", 0) + 1
                continue
            pl.instances = inst @ pl.matrix
        if cls.endswith("SplineMeshComponent"):
            pl.spline = q.get("SplineParams") if isinstance(q.get("SplineParams"), dict) else {}
            pl.spline = {**pl.spline, "ForwardAxis": q.get("ForwardAxis")}
        level.placements.append(pl)
    return level


def read_world(packages, name: str, *, depth: int = 3) -> Level:
    """A persistent level with every streamed sub-level folded in (their transforms applied)."""
    templates = Templates(packages)
    root = packages.open(name)
    if root is None:
        raise UE4Error(f"{name}: no such map")
    out = read_level(root, packages, templates)
    queue = [(s, 1) for s in out.sublevels]
    seen = {name.lower()}
    while queue:
        sub, d = queue.pop(0)
        if sub.path.lower() in seen or d > depth:
            continue
        seen.add(sub.path.lower())
        pkg = packages.open(sub.path)
        if pkg is None:
            out.skipped["sub-level not found"] = out.skipped.get("sub-level not found", 0) + 1
            continue
        lv = read_level(pkg, packages, templates)
        for pl in lv.placements:
            pl.matrix = pl.matrix @ sub.matrix
            if pl.instances is not None:
                pl.instances = pl.instances @ sub.matrix
            out.placements.append(pl)
        for k, v in lv.skipped.items():
            out.skipped[k] = out.skipped.get(k, 0) + v
        queue += [(SubLevel(s.path, s.matrix @ sub.matrix), d + 1) for s in lv.sublevels]
    return out
