"""The made-up example the packed program runs on a clean machine (tools/check_package.py): an Unreal 5 game's
containers, LZ4-packed, with one World Partition map of ground, a merged building mesh and a lake, listed and turned
into a level."""

from __future__ import annotations

import struct
from pathlib import Path
from unittest import mock

import lz4.block

from tests import test_unreallevel as level
from tests.unreal_fixtures import name_batch, unversioned, write_container, zen_package

#: The classes of the tests' map, and the two the structures need.
CLASSES = {**level.CLASSES, 7: "/Script/Engine.WorldPartitionHLOD", 8: "/Script/Engine.StaticMeshComponent"}
TRIANGLE = struct.pack("<9f", 0, 0, 0, 1, 0, 0, 0, 1, 0)  # the tests' mesh


def _mesh(corners, body: int) -> bytes:
    data = level._mesh_native(body, bounds=True)
    assert data.count(TRIANGLE) == 1
    return data.replace(TRIANGLE, struct.pack("<9f", *(c for p in corners for c in p)))


def _map(names, exports, bulk=()) -> bytes:
    """The tests' landscape package with a lake and a building mesh the HLOD component places."""
    def name(text: str) -> int:
        names.append(text)
        return len(names) - 1

    def add(text: str, cls: int, data: bytes = b"", outer: int | None = None) -> int:
        exports.append({"name": name(text), "cls": level.SCRIPT | cls, "data": data, **({} if outer is None else {"outer": outer})})
        return len(exports) - 1

    names, exports = list(names), list(exports)
    for text, corners in (("WaterInfoMesh", [(900, 1900, 1500), (6000, 1900, 1500), (900, 6000, 1500)]),
                          ("Houses", [(1200, 2200, 800), (1500, 2200, 800), (1200, 2600, 1400)])):
        mesh = add(text, 5, _mesh(corners, len(exports) + 2))
        add("BodySetup_0", 6, outer=mesh)
    lo, hi = [min(c) for c in zip(*corners)], [max(c) for c in zip(*corners)]
    bounds = [(a + b) / 2 for a, b in zip(lo, hi)] + [(b - a) / 2 for a, b in zip(lo, hi)] + [400.0]
    actor = add("HLOD0", 7)
    add("Component0", 8, unversioned([4]) + struct.pack("<i", mesh + 1) + struct.pack("<7d", *bounds), outer=actor)
    return zen_package(names, exports, bulk=bulk)


def _script_objects() -> bytes:
    """The game's list of engine classes, as `global.utoc` holds it."""
    packages = sorted({p.split(".")[0] for p in CLASSES.values()})
    names = packages + [p.split(".")[1] for p in CLASSES.values()]
    package_id = {p: level.SCRIPT | 100 + i for i, p in enumerate(packages)}
    rows = [(i, 0, package_id[p], 3 << 62, 0) for i, p in enumerate(packages)]
    rows += [(len(packages) + i, 0, level.SCRIPT | n, package_id[p.split(".")[0]], 0) for i, (n, p) in enumerate(CLASSES.items())]
    return name_batch(names) + struct.pack("<i", len(rows)) + b"".join(struct.pack("<IIQQQ", *r) for r in rows)


def _lz4(utoc: Path) -> None:
    """Packs the blocks of a container the tests wrote stored."""
    toc, ucas, out = bytearray(utoc.read_bytes()), utoc.with_suffix(".ucas").read_bytes(), bytearray()
    _head, entries, blocks = struct.unpack_from("<3I", toc, 20)
    at = 144 + 22 * entries
    for i in range(at, at + 12 * blocks, 12):
        start, size = int.from_bytes(toc[i:i + 5], "little"), int.from_bytes(toc[i + 5:i + 8], "little")
        packed = lz4.block.compress(ucas[start:start + size], store_size=False)
        toc[i:i + 12] = len(out).to_bytes(5, "little") + len(packed).to_bytes(3, "little") + size.to_bytes(3, "little") + b"\1"
        out += packed
    toc[at + 12 * blocks:at + 12 * blocks] = b"LZ4".ljust(32, b"\0")
    struct.pack_into("<I", toc, 20 + 4 * 4, 1)  # one compression method
    utoc.write_bytes(bytes(toc))
    utoc.with_suffix(".ucas").write_bytes(bytes(out))


def make(folder: Path) -> dict:
    with mock.patch.object(level, "_package", _map):
        land = level._landscape_package([(x * level.SIZE, y * level.SIZE) for y in range(8) for x in range(8)])
    paks = folder / "game" / "Testgame" / "Content" / "Paks"
    _lz4(write_container(paks, "pakchunk0-Windows", {"Maps/Isle/Isle_WP.umap": land,
                                                     "Maps/Isle/Isle_WP/_Generated_/Cell0.umap": bytes(64)},
                         mount="../../../Testgame/Content/"))
    utoc = write_container(paks, "global", {"ScriptObjects": _script_objects()})
    toc = bytearray(utoc.read_bytes())
    toc[144 + 11] = 5  # the kind of its one chunk: script objects
    utoc.write_bytes(bytes(toc))
    return {"run": [["heat3d-gamefiles", "ue-maps", "game"], ["heat3d-gamefiles", "ue-map", "game", "Isle"]],
            "expect": ["levels/game/Isle.glb"]}
