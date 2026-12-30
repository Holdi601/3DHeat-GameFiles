---
title: Levels of detail and the budget
parent: Course export
nav_order: 4
---

# Levels of detail and the budget

A **triangle** is a tiny flat piece of a 3D model. More triangles means a
bigger, slower file. The **budget** is a limit on how many. A **level of
detail** is a simpler copy of a model, used when it is far away.

The finest level of everything placed around a circuit is several million
triangles. For example, hundreds of guardrail segments and tyre stacks at about a
thousand triangles each. A city corridor holds over a hundred thousand copies. So every
course export gives the placed models a **triangle budget** and decides, per
model, which level of detail it is drawn at, and, if needed, which copies to leave
out.

The scheme was written for Forza
([`forzaplacement.py`](https://github.com/Holdi601/3DHeat-GameFiles/blob/main/heat3d_gamefiles/forzaplacement.py):
`choose_levels`, `auto_budget`, `_fit`), and BeamNG and AC Rally reuse its parts.
The terrain does not count against the budget.

## Distance bands

Each copy's distance to the driving is measured in the ground plane, to the
nearest lap sample. The lap is thinned to at most 1,000 points first, which costs
a few metres of precision and nothing that matters here. Copies then fall into
three bands, and each (model, band) pair is budgeted separately:

| Band | Distance | Starts at |
|---|---|---|
| near | under 25 m (`NEAR`) | the finest level |
| middle | 25-60 m (`FAR`) | one level coarser |
| far | 60 m and more | the coarsest level |

Without a route (Forza `terrain --box`), distance is measured to the middle of the
box.

## Stepping down to fit

![How placed models step down to fit the budget](assets/img/detail-budget.svg)

The cost of a (model, band) entry is copies x triangles at its current level.
While the total is over the budget, the entry costing most steps down one level,
and that repeats until the total fits or nothing can step further. Pinned entries
never step:

| Game | Pinned at full detail |
|---|---|
| Forza | kerbs (`road_gen_rum*`) |
| BeamNG | kerbs, and every shape that carries driving surface |
| AC Rally | kerbs |

The Forza summary reports this as
`N of M models drawn at a coarser level to fit the budget`.

## The automatic budget

Without `--detail-budget`, the budget sizes itself so that **no copy is left
out**:

```
budget = max(1,500,000, 1.25 x sum(copies x coarsest level))
```

Pinned entries count at their finest level. The 25% (`HEADROOM`) lets things
beside the road keep some detail. On a country circuit this is the 1.5 million
floor (`DEFAULT_BUDGET`). On a city course, where the corridor holds over a hundred thousand
copies, it grows
to over ten million, and the file to several hundred MB. The viewer loads that.

## A budget you give

`--detail-budget N` is a **ceiling**. Levels step down as above. If even the
coarsest levels do not fit, copies are left out:

| Game | Order copies are left out in |
|---|---|
| Forza | first everything 25 m or more from the driving, then what stands beside the road; within each group, what looks smallest from the road first: largest distance / size (size = the model's bounding-box diagonal times its largest scale, at least 0.25 m) |
| BeamNG | furthest from the driving first |
| AC Rally | furthest from the driving first, as BeamNG |
| Battlefield 6 | smallest first: bounding-box diagonal times scale |

Kerbs (and, for BeamNG, driving-surface models) are never left out, so a budget
smaller than they cost on their own is exceeded by them and by nothing else.

The tool uses distance over size for Forza because, ordered by distance alone, an
air-conditioning unit on a wall nine metres away outlives the twenty-metre facade
it hangs on, twelve metres away. Things beside the road go last whatever their
size, because a three-metre barrier five metres from the line is the edge of the
track, while a fifty-metre building sixty metres back is scenery.

The summary reports
`N of M copies left out to fit the budget, the smallest and furthest from the driving first (--detail-budget raises it)`
(Forza), or `N copies left out to fit the budget, the furthest from the driving first (--detail-budget raises it)`
(BeamNG, AC Rally).

## Whole buildings (Forza)

A whole-building stand-in counts as one copy, at a distance measured to the
building's nearest edge. It is kept or left out as a unit. The modular pieces it
replaces are not budgeted at all. See
[Forza Horizon](https://holdi601.github.io/3DHeat-Ext-Forza/course-forza-horizon.html#buildings-drawn-whole).

## What a level of detail is, per game

| Game | Levels come from |
|---|---|
| Forza | the per-triangle level mask of the model's `Mesh` submeshes (bit `level + 1`); `0xFFFF` breakable pieces only for a model with no marked level |
| BeamNG | the `.cdae` shape's `details` with a non-negative size, largest first; for `.dae`, the trailing number on mesh node names (`barrier75`, `barrier40`) |
| AC Rally | the static mesh's stored levels of detail, finest first |
| Battlefield 6 | the MeshSet's levels of detail, finest first, counting only the sections drawn (not the shadow and depth-only copies), and not a last level that is a distant-view stand-in (`M_LastLod`, `M_Billboard`, `M_Vista` materials: a pylon's lattice becomes a solid spike) |

Battlefield 6's `level` has no lap, so there are no distance bands: each mesh is
one entry, every copy at the same level. The automatic budget is the formula
above with the terrain backdrop pinned; the heightfield is outside the budget
and sized by `--ground-spacing`. Under a budget you give, once every mesh
is at its coarsest, copies are left out smallest first, size being the mesh's
bounding-box diagonal times the copy's scale, since there is no driving to
measure distance from. The terrain backdrop is never left out. A level comes to
about ten million triangles automatically.

## Detail steps for 3DHeat (`lod-steps`)

A level written as one baked mesh has one shape: 3DHeat's **Level detail** (Full,
Auto, Simplified) has nothing to choose from. `lod-steps` gives it steps without
changing what Full draws (`heat3d_gamefiles/lodcells.py`):

- the `structure:` parts are cut into cells of the map, about 120,000 triangles
  each, by where their triangles lie;
- each cell becomes one placed kind (`EXT_mesh_gpu_instancing`, one placement,
  `extras.drawAs = "structure"`). Its finest shape is the cell's own triangles
  exactly as written, bit for bit once its placement is added back; triangles
  repeated on one spot are kept once, as 3DHeat does with baked ones;
- then up to three simplified shapes, each about a quarter of the one before.
  The corners are clustered on a grid and each moves onto an existing corner of
  its box, so no corner moves further than one box, UVs, normals and colours
  stay those of real corners, and seams between materials stay closed;
- `extras.lodDistances`: how far each shape is drawn, where the next one's error
  is under one pixel on a 1080-pixel, 60-degree view; `extras.lodSource =
  "simplified"` tells 3DHeat the coarser shapes are ours, so Full draws the
  finest everywhere.

Ground, water, navigation meshes, placed kinds a game already has, helpers and
parts with layer weights stay as they were. A level under 50,000 structure
triangles, or one that has steps already, is left alone. Game readers run it
after writing a level; by hand:

```text
python -m heat3d_gamefiles lod-steps <level.glb> [-o <out.glb>] [--cell-triangles N] [--tolerance-px P]
```

The file grows by about a third of its structure geometry. An object a replay
can break (`... breakable <id>` in its node's name) stays one in its cell: its
corners carry its number (`_BREAKABLE`, counted from 1 in the cell's
`extras.breakables`) in every shape, so 3DHeat can take it out of the level.

### The game's own levels of detail (`placedkinds.py`)

Simplified shapes are the second choice. A reader that has a model's own levels
of detail writes them with `heat3d_gamefiles.placedkinds.add_placed_kinds`: each
model once per level, its copies as placements, `extras.lodDistances` the
distances at which the game changes from one to the next (`distance_of_pixels`
for a size in pixels, `distance_of_screen_size` for Unreal's share of the
screen). `worth_placing` says which models gain by it; the rest stays baked and
gets the detail steps above. The file then holds a model's triangles once however
many copies stand in the level.

## Choosing a number

| You want | Try |
|---|---|
| everything, full detail near the road | leave it automatic |
| a file a few times smaller | `--detail-budget 500000` with `--texture-size 1024` |
| ground only | `--no-placed` (no budget involved) |
