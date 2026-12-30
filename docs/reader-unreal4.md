---
title: Unreal 4 packages
parent: Archive readers
nav_order: 3
---

# Unreal 4 packages, meshes and levels

Unreal 4 games ship their content as cooked packages inside `.pak` archives
([Unreal .pak](reader-unreal-pak.md) lists and extracts them). A package is a
`.uasset` header with its data in a `.uexp` beside it (and large buffers in a
`.ubulk`). These readers go from the package down to geometry and placements,
as far as a course needs. They follow the layout Unreal 4.26 cooks (4.23-4.27
read the same way) and are tested on packages built that way; no Unreal 4
game with plain *versioned* packages was installed to check them against yet.
They were checked on a racing game's 4.2x tracks (unversioned headers, tagged
properties): placements, meshes with their UVs and sections, and textures.

| Layer | Module |
|---|---|
| packages: summary, names, imports, exports, tagged properties | [`unreal4.py`](https://github.com/Holdi601/3DHeat-GameFiles/blob/main/heat3d_gamefiles/unreal4.py) |
| static and skeletal meshes | [`unreal4mesh.py`](https://github.com/Holdi601/3DHeat-GameFiles/blob/main/heat3d_gamefiles/unreal4mesh.py) |
| levels: placed and instanced meshes, streamed sub-levels | [`unreal4level.py`](https://github.com/Holdi601/3DHeat-GameFiles/blob/main/heat3d_gamefiles/unreal4level.py) |
| textures: the pixels of a `Texture2D` level | [`unreal4texture.py`](https://github.com/Holdi601/3DHeat-GameFiles/blob/main/heat3d_gamefiles/unreal4texture.py) |

## Packages (`unreal4.py`)

`Package4(uasset, uexp)` reads the summary (`FPackageFileSummary`: legacy
version -7 for 4.26, -8 for Unreal 5's legacy packages; the file version, or
4.26's 522 when the package was cooked without one; custom versions; flags;
the engine version), the name map, the import map and the export map
(`FObjectExport` with 64-bit sizes and the template index). An export's
`SerialOffset` counts from the start of the `.uasset`, so its data is read
from the `.uexp` at `SerialOffset - TotalHeaderSize`.

`properties(export)` reads its **tagged properties**: each with its name,
type and size, so no class schema is needed. Values: numbers, names,
strings, object references (`ObjectRef`, a package index), soft paths
(`SoftPath`), enums, arrays (of structs too, with their inner tag), and
structs - the engine's fixed-layout ones (`Vector`, `Rotator`, `Quat`,
`Color`, `Box`, ...) as tuples, the rest as nested properties. Maps, sets and
texts are kept as their bytes. It returns where the export's native data
starts (after the GUID flag).

A package cooked with **unversioned properties** (`PKG_UnversionedProperties`,
common in Unreal 5) needs the game's class schemas and is refused with
`UE4Error`, saying so.

`Packages4([PakArchive, ...])` finds packages by their `/Game/...` name
(`/Engine/...`, `/<Plugin>/...`) or their path in the pak.

## Meshes (`unreal4mesh.py`)

`read_static_mesh4(package)` walks `UStaticMesh`'s native data: strip flags,
`bCooked`, body setup, sockets, then per level of detail its sections, the
maximum deviation, the cooked-out and inlined flags, the position buffer, the
tangent and UV buffer (half or full precision UVs), the colour buffer and the
index buffers, then the bounds. The fields that differ between 4.2x versions
(how many flags a section carries, whether an index buffer has its "expand to
32 bits" flag, an adjacency buffer) are tried in turn; the reading that lands
on a well-formed next level, or on sane bounds after the last, wins. The
mesh's material slots come from its `StaticMaterials` property.

`read_skeletal_mesh4(package)` finds a skeletal mesh's levels by the shape of
their buffers: a position buffer is `[stride 12][n][element 12][n]` and
`12 n` bytes, its index container the well-formed `[width][width][count]`
array ending where it starts, whose largest index is `n - 1`. A static mesh
the walk cannot read falls back to the same search. That path gives one
section per level.

After the last level 4.2x versions write a run that varies (more buffer
sizes, the inlined level count, a ray tracing flag, a distance field flag per
level), so the bounds are found by what follows them: the
`bLODsShareStaticLighting` flag and eight cooked screen sizes (1 and a float
each). The screen sizes are kept as `StaticMesh.screen_sizes`: level i is drawn
while the mesh's bounding sphere covers at least that share of the screen.

Positions are Unreal's: centimetres, X forward, Y right, Z up.

## Levels (`unreal4level.py`)

`read_level(package, packages)` lists every mesh a map places:
`StaticMeshComponent` and its subclasses (instanced, hierarchical instanced,
foliage, spline mesh), each with its world matrix from `RelativeLocation`,
`RelativeRotation` and `RelativeScale3D` up the `AttachParent` chain, its
material overrides and whether it is visible. A cooked level writes only what
differs from an object's archetype, so a property a component leaves out -
typically a blueprint component's mesh - is read from its template (the
export its `TemplateIndex` names, in this package or another). Instanced
components add `PerInstanceSMData` (a 4x4 matrix an instance). Streaming
level objects give the sub-levels with their `LevelTransform`;
`read_world(packages, name)` folds them in. An object property inherited from a
template in another package is kept as the path it names there (`Resolved`),
since its index means nothing in the map's package.

## Textures (`unreal4texture.py`)

`read_texture4(package, largest=2048)` finds the cooked platform data by its
shape (width, height, slices, the format string), reads the mip table (each
level's cooked flag, bulk data header and size) and decodes the largest level
no bigger than `largest` whose bytes are stored: inline in the export, in the
`.ubulk` at the level's offset, or at the end of the package. Optional levels
(`.uptnl`) are skipped.

Matrices are row vectors (`v' = v @ M`) in Unreal's centimetres, Z up.

## Not read

Encrypted archives without the key; unversioned properties; Nanite data;
spline mesh deformation (the parameters are kept, the mesh is not bent);
landscape heightfields of Unreal 4.
