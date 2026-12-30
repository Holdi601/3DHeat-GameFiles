"""
A level's repeated models as placed kinds, each in the game's own levels of detail.

A level written as one baked mesh holds every copy of every model in one shape. Here a model is written once per
level of detail the game has of it, and its copies as placements (glTF ``EXT_mesh_gpu_instancing``), the way 3DHeat's
"Plants and placed models" (docs/model-levels.md) reads them: one node a kind, its mesh the finest shape,
``extras.lods`` the coarser ones, ``extras.lodDistances`` how far each is drawn in the game, ``drawAs: "structure"``.

``add_placed_kinds`` puts them into a level that is written already (the ground, water, what stays baked), before
``lodcells.add_lod_steps`` cuts what is left into cells of its own. What a caller has to know of its game is the
distance a shape is drawn to; ``distance_of_pixels`` and ``distance_of_screen_size`` turn the two usual measures
(a size on screen in pixels, a share of the screen) into it.
"""

from __future__ import annotations

import hashlib
import json
import math
from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

from .glb import _jpeg, _png, compute_normals
from .lodcells import REF_FOCAL_PX, _accessor, _Bin, _write, read_glb

#: Half the height of the viewer's reference view (60 degrees high) at distance 1.
_REF_TAN = math.tan(math.pi / 6)

#: Fewer triangles than this over all its copies, or a single shape in fewer copies than `MIN_COPIES`: `worth_placing`
#: says to leave it to the baked mesh (a kind is at least one draw a patch of the map).
MIN_TRIANGLES = 3000
MIN_COPIES = 8


@dataclass
class Surface:
    """The triangles of one look in one shape, in the model's own space (Y up, the level's unit)."""

    positions: np.ndarray
    faces: np.ndarray
    #: Unit normals, or None: worked out from the triangles.
    normals: np.ndarray | None = None
    #: With a texture: may run past 0..1, the image repeats.
    uvs: np.ndarray | None = None
    colour: tuple[float, float, float] | None = None
    #: 8-bit sRGB, (height, width, 3 or 4). The same array in several surfaces is written once.
    texture: np.ndarray | None = None
    #: With four channels: cut out below this alpha, drawn from both sides.
    alpha_cutoff: float | None = None
    glass: bool = False
    #: With a texture: what each corner multiplies its texel by, (n, 3) in 0..1, as the image stores its colours (sRGB).
    tints: np.ndarray | None = None


@dataclass
class Kind:
    """One model: its shapes finest first, and where it stands."""

    name: str
    levels: list[list[Surface]]
    #: (n, 4, 4): a point goes to ``p @ m[:3, :3] + m[3, :3]`` (row vectors, the translation in the last row).
    matrices: np.ndarray
    #: How far each shape but the last is drawn, in level units, for a copy of size 1 (see `distance_of_pixels`).
    distances: list[float] | None = None
    #: The levels' names (`extras.levels`).
    labels: list[str] = field(default_factory=list)
    #: What it is, e.g. ``buildings`` (`extras.family`).
    family: str | None = None
    #: A building or object (True), or a plant.
    structure: bool = True
    #: More of the node's `extras`, as the melted parts have them (``{"destructible": True}``).
    extras: dict = field(default_factory=dict)


def distance_of_pixels(radius: float, pixels: float) -> float:
    """How far away a model of `radius` is `pixels` in radius on the reference view (1080 pixels, 60 degrees high)."""
    return radius * REF_FOCAL_PX / max(pixels, 1e-6)


def distance_of_screen_size(radius: float, size: float) -> float:
    """How far away a model of `radius` covers the share `size` of the view's height (Unreal's ScreenSize)."""
    return radius / _REF_TAN / max(size, 1e-6)


def worth_placing(copies: int, triangles: list[int]) -> bool:
    """Whether a model of these shapes in this many copies is better placed than baked."""
    if copies * triangles[0] < MIN_TRIANGLES:
        return False
    return copies >= MIN_COPIES or len(triangles) > 1


def _size_of(matrices: np.ndarray) -> np.ndarray:
    """Each placement's size: the longest of its three axes."""
    return np.sqrt((matrices[:, :3, :3].astype(np.float64) ** 2).sum(axis=2).max(axis=1))


def _size_groups(sizes: np.ndarray) -> list[np.ndarray]:
    """Copies of about one size together (within a factor of two): a big copy keeps its shape further out."""
    step = np.round(np.log2(np.maximum(sizes, 1e-9))).astype(np.int64)
    return [np.flatnonzero(step == s) for s in np.unique(step)]


def add_placed_kinds(path: str | Path, kinds: list[Kind], *, map_name: str = "level", max_bytes: int = 2**32 - 2**26) -> dict:
    """
    Write `kinds` into the level at `path`, in place. Returns ``{"kinds", "copies", "triangles": [finest shapes, all
    copies], "unique": triangles written}``. Raises `ValueError` when the file would grow past `max_bytes`, the level
    left as it was.
    """
    path = Path(path)
    doc, binary = read_glb(path)
    out = _Bin()
    out.add(binary)
    for key in ("bufferViews", "accessors", "materials", "meshes", "nodes"):
        doc.setdefault(key, [])
    scene = doc["scenes"][doc.get("scene", 0)]["nodes"] if doc.get("scenes") else None
    stats = {"kinds": 0, "copies": 0, "triangles": 0, "unique": 0}
    materials: dict[tuple, int] = {}
    images: dict[int, int] = {}
    sampler: list[int] = []
    # The images the file has: one that melted parts draw too is not written again.
    held: dict[bytes, int] = {}
    for i, im in enumerate(doc.get("images", [])):
        if "bufferView" in im:
            view = doc["bufferViews"][im["bufferView"]]
            start = view.get("byteOffset", 0)
            held.setdefault(hashlib.sha1(binary[start : start + view["byteLength"]]).digest(), i)

    def image(texture: np.ndarray, masked: bool) -> int:
        if id(texture) in images:
            return images[id(texture)]
        if not sampler:
            doc.setdefault("samplers", []).append({"magFilter": 9729, "minFilter": 9987, "wrapS": 10497, "wrapT": 10497})
            sampler.append(len(doc["samplers"]) - 1)
        data = _png(texture) if masked else _jpeg(texture)
        mark = hashlib.sha1(data).digest()
        if mark not in held:
            at, length = out.add(data)
            doc["bufferViews"].append({"buffer": 0, "byteOffset": at, "byteLength": length})
            doc.setdefault("images", []).append({"bufferView": len(doc["bufferViews"]) - 1, "mimeType": "image/png" if masked else "image/jpeg"})
            held[mark] = len(doc["images"]) - 1
        doc.setdefault("textures", []).append({"source": held[mark], "sampler": sampler[0]})
        images[id(texture)] = len(doc["textures"]) - 1
        return images[id(texture)]

    def material(s: Surface) -> int:
        masked = s.texture is not None and s.texture.shape[2] == 4 and s.alpha_cutoff is not None
        tinted = s.texture is not None and s.tints is not None
        key = (None if s.texture is None else id(s.texture), masked, s.glass, tinted)
        if key not in materials:
            pbr: dict = {"metallicFactor": 0.0, "roughnessFactor": 1.0}
            if s.texture is not None:
                pbr["baseColorTexture"] = {"index": image(s.texture, masked)}
            m: dict = {"name": f"placed {len(materials)}", "pbrMetallicRoughness": pbr}
            if s.glass:
                m.update(alphaMode="BLEND", extras={"kind": "glass"})
                pbr["baseColorFactor"] = [1.0, 1.0, 1.0, 0.35]
            elif masked:
                m.update(alphaMode="MASK", alphaCutoff=float(s.alpha_cutoff), doubleSided=True)
            if tinted:
                m.setdefault("extras", {})["tintByVertexColor"] = True
            doc["materials"].append(m)
            materials[key] = len(doc["materials"]) - 1
        return materials[key]

    def primitive(s: Surface, foot: np.ndarray) -> dict:
        used, faces = np.unique(np.asarray(s.faces, np.int64), return_inverse=True)
        faces = faces.reshape(-1, 3)
        p = np.asarray(s.positions, np.float64)[used]
        n = compute_normals(p, faces) if s.normals is None else np.asarray(s.normals, np.float64)[used]
        if not np.isfinite(p).all() or not np.isfinite(n).all():
            raise ValueError("a placed model has corners that are not finite")
        packed = np.zeros((len(p), 4), np.int8)
        packed[:, :3] = np.clip(np.round(n * 127.0), -127, 127)
        view, _ = out.add(packed.tobytes())
        doc["bufferViews"].append({"buffer": 0, "byteOffset": view, "byteLength": packed.nbytes, "byteStride": 4, "target": 34962})
        doc["accessors"].append({"bufferView": len(doc["bufferViews"]) - 1, "componentType": 5120, "count": len(p), "type": "VEC3", "normalized": True})
        att = {"POSITION": _accessor(doc, out, (p - foot).astype(np.float32), target=34962, minmax=True), "NORMAL": len(doc["accessors"]) - 2}
        if s.texture is not None:
            if s.uvs is None:
                raise ValueError("a textured surface needs UVs")
            att["TEXCOORD_0"] = _accessor(doc, out, np.asarray(s.uvs, np.float32)[used], target=34962)
        if s.texture is None or s.tints is not None:
            c = np.full((len(p), 4), 255, np.uint8)
            own = np.asarray(s.colour or (0.6, 0.6, 0.6)) if s.texture is None else np.asarray(s.tints, np.float64)[used]
            c[:, :3] = np.clip(np.round(own * 255.0), 0, 255)
            att["COLOR_0"] = _accessor(doc, out, c, normalized=True, target=34962)
        index = faces.reshape(-1).astype(np.uint16 if len(p) < 65536 else np.uint32)
        return {"attributes": att, "indices": _accessor(doc, out, index, target=34963), "material": material(s), "mode": 4}

    for kind in kinds:
        levels = [[s for s in level if len(s.faces)] for level in kind.levels]
        matrices = np.asarray(kind.matrices, np.float64)
        if not len(matrices) or not levels or not levels[0]:
            continue
        # A shape that draws nothing ends the list: past it the game shows no model at all.
        levels = levels[: next((i for i, level in enumerate(levels) if not level), len(levels))]
        corners = np.concatenate([np.asarray(s.positions, np.float64)[np.unique(s.faces)] for s in levels[0]])
        low, high = corners.min(axis=0), corners.max(axis=0)
        # The foot at the origin: a copy's distance is measured from there, and some models are modelled far from it.
        foot = np.array([(low[0] + high[0]) / 2, low[1], (low[2] + high[2]) / 2])
        ids = []
        for i, level in enumerate(levels):
            doc["meshes"].append({"name": kind.name if i == 0 else f"{kind.name} {i}", "primitives": [primitive(s, foot) for s in level]})
            ids.append(len(doc["meshes"]) - 1)
        triangles = [sum(len(s.faces) for s in level) for level in levels]
        stats["unique"] += sum(triangles)
        sizes = _size_of(matrices)
        for group in _size_groups(sizes):
            m = matrices[group]
            at = foot @ m[:, :3, :3] + m[:, 3, :3]
            rows = np.concatenate([np.transpose(m[:, :3, :3], (0, 2, 1)), at[:, :, None]], axis=2).astype(np.float32)
            attributes = {"TRANSLATION": _accessor(doc, out, at.astype(np.float32), minmax=True)}
            for r in range(3):
                attributes[f"_ROW{r}"] = _accessor(doc, out, rows[:, r, :])
            extras: dict = {**kind.extras, "kind": kind.name, "lods": ids[1:], "triangles": triangles, "count": len(group), "height": round(float(high[1] - low[1]), 3)}
            if kind.structure:
                extras["drawAs"] = "structure"
            if kind.family:
                extras["family"] = kind.family
            if kind.labels:
                extras["levels"] = kind.labels[: len(levels)]
            if kind.distances and len(levels) > 1:
                size = float(np.median(sizes[group]))
                run, last = [], 0.0
                for d in kind.distances[: len(levels) - 1]:
                    last = max(float(d) * size, last * 1.01, 0.001)
                    run.append(round(last, 3))
                extras["lodDistances"] = run
            doc["nodes"].append({"name": f"{'props' if kind.structure else 'plants'}:{map_name} {kind.name}", "mesh": ids[0], "extensions": {"EXT_mesh_gpu_instancing": {"attributes": attributes}}, "extras": extras})
            if scene is not None:
                scene.append(len(doc["nodes"]) - 1)
            stats["kinds"] += 1
            stats["copies"] += len(group)
            stats["triangles"] += len(group) * triangles[0]
    if not stats["kinds"]:
        return stats
    for name in ("EXT_mesh_gpu_instancing", "KHR_mesh_quantization"):
        if name not in doc.setdefault("extensionsUsed", []):
            doc["extensionsUsed"].append(name)
    if "KHR_mesh_quantization" not in doc.setdefault("extensionsRequired", []):
        doc["extensionsRequired"].append("KHR_mesh_quantization")
    if out.size + len(json.dumps(doc, separators=(",", ":"))) + 64 > max_bytes:
        raise ValueError(f"the level would grow past {max_bytes} bytes")
    _write(path, doc, out)
    return stats
