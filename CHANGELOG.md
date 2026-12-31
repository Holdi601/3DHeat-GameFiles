# Changelog

Releases are tagged `v<VERSION>`. Each entry names what changed; the **Docs**
section below says which documentation page explains each feature.

## 1.8.1

- **Maps can have several levels of detail.** The game converters that use this toolbox can now write maps that stay
  smooth far away and exact close up.
- **Unreal Engine 4 maps come out right.** Some models lost their texture placement, and some were given the wrong
  material.
- **Looking for new maps no longer slows the PC down.** Big game files are read again only when the game was
  updated.
- **Coming from 1.5.0 or older:** updating inside the old program does not work on Windows. Close it, click the file
  that ends in `windows-x64.zip` under **Assets** on this page, unpack it into a new folder and start it from there.
  Your settings stay. You do this only once: after that, updates install themselves. If you use the 3DHeat app, it
  updates its tools for you.

### Details

- Placed kinds: a tint a corner on a textured surface (`Surface.tints`); an image the level has is not written again;
  `Kind.extras` go to its nodes.
- A check for new maps reads a game's item lists and hashes its big archives again only when the game or the tool changed,
  and no longer holds the PC up while it runs.
- Everything since 1.5.0 is in this version too; the changes of 1.6.0 to 1.8.0 are listed in `CHANGELOG.md`.

## 1.8.0

- A level's repeated models as placed kinds in the game's own levels of detail (`placedkinds.py`): one node a model
  with its placements (`EXT_mesh_gpu_instancing`, exact rows), each level once, `extras.lodDistances` from the game's
  sizes on screen (`distance_of_pixels`, `distance_of_screen_size`). Added to a level that is written already.
- Unreal 5 meshes: each level's size on screen (`StaticMesh.screen_sizes`), as Unreal 4's had already.
- `lod-steps`: an object a replay can break (`... breakable <id>` in its node's name) stays one in its cell, in every
  shape (`_BREAKABLE` at the corners, `extras.breakables`), so a level with destruction can have detail steps.

## 1.7.1

- `lod-steps`: a corner whose only face was a repeat (left out) is never taken for a coarser shape; on some maps
  such a corner of another material stopped the write ("a corner taken from another material").

## 1.7.0

- Detail steps for baked levels (`lodcells.py`, verb `lod-steps`): a level's `structure:` parts cut into
  cells of the map, each a placed kind whose finest shape is the cell's triangles bit for bit and whose
  coarser shapes (about 1/4, 1/16, 1/64) are grid-clustered onto existing corners, with
  `extras.lodDistances` from each step's error (one pixel at 1080p) and `extras.lodSource = "simplified"`,
  so 3DHeat's Level detail has real steps while Full stays the level as written. Game readers call
  `add_lod_steps` after writing a level.

## 1.6.0

- Unreal 4 textures (`unreal4texture.py`): a `Texture2D`'s cooked levels (DXT1/3/5, BC4/5/7, BGRA8, G8)
  from the `.ubulk`, inline in the export or at the end of the package; the largest level up to a size.
- Unreal 4 meshes: the bounds after the last level are found by the screen sizes that follow them, so the
  extra fields 4.26 writes there (more buffer sizes, the inlined level count, distance field flags) no
  longer send real meshes to the buffer scan (which loses UVs and sections). Each level's screen size is
  kept (`StaticMesh.screen_sizes`).
- Unreal 4 levels: a component's mesh and materials inherited from a template in another package (a
  blueprint) are that package's references; they were read as the map's, naming the wrong objects.

## 1.5.0

- Unreal 4 cooked packages (`unreal4.py`): the `.uasset` summary (4.26, and Unreal 5's legacy headers),
  name, import and export maps, data from the `.uexp`, tagged properties of every kind; packages by
  `/Game/...` name out of paks. Unversioned properties are refused with a clear message.
- Unreal 4 meshes (`unreal4mesh.py`): static meshes level by level (sections, positions, UVs, indices,
  bounds, material slots), skeletal meshes and unreadable static ones by their buffers' shape.
- Unreal 4 levels (`unreal4level.py`): placed, instanced and foliage meshes with world matrices, archetype
  properties from templates, streamed sub-levels with their transforms.

## 1.4.0

- `plugin.json`: the manifest 3DHeat's Games page reads to know what this tool does, which games it is
  for and how to call it. The release archive carries it and the tool's icon (`icon-64.png`) beside the
  program.
- The shared app (3DHeat extractor kit) with new-content detection: `status --json` reports content
  entries and the install's new items beside the maps, and `check-new [--json] [--auto-extract]` is the
  unattended check that skips the game while it runs or updates and extracts only what is new (never
  replaces files).
- Outputs made before the extract record (`.heat3d-extract.json`) existed are no longer all called
  outdated: when every output is newer than the game files it was made from it counts as current
  (`"untracked": true` in `status --json`), otherwise outdated.

## 1.3.0

- Its own icon: the 3DHeat cube with a text badge for its game (letters in 3DHeat's colours), as the
  program, window, taskbar and docs icon.
- A new window: the 3DHeat look in dark and light (follows the system, switchable), the logo and
  icon, sharp at any display scaling. Four steps: find the game (each requirement with its fix),
  choose (maps ticked when there is something to do, filters, search; jobs with their fields
  inline), work (progress, time left, cancel), done (open in 3DHeat, open the output folder, and
  for a failure what went wrong and what to do, copy details, report a problem).
- No console window on Windows: the program is a window program. From a terminal it still prints
  as before; `heat3d-gamefiles-cli.cmd` beside it waits for it in a terminal and passes its exit code.
- The update offer in the same look: Update now / Later / Skip this version, and "Update
  automatically" from the dialog.
- CI draws every page and dialog of the window (on Linux under a virtual display) and checks the
  Windows build is a window program.

## 1.2.0

- A standalone program for Windows, Linux and macOS (no Python needed), built by CI with a `SHA256SUMS` file.
  Without arguments it opens a window: what is missing (Oodle library, disk space), the levels folder, an
  Unreal 5 game's maps and the export of one of them, what a file is and what an archive holds, and updates.
  `--check --json` and `status --json` for scripts. `heat3d_gamefiles.__version__` is set.
- Updates ask first (update now / later / skip this version) unless automatic updates were chosen
  (`--auto-update`, the window's checkbox, or `HEAT3D_AUTO_UPDATE=1`); `heat3d_update.startup` asks through the
  same code.

## 1.1.0

- Each game's reader is its own project now, so it can be installed, updated,
  maintained or withdrawn on its own: Forza (3DHeat-Ext-Forza, `heat3d-forza-maps`),
  Battlefield/Frostbite (3DHeat-Ext-Battlefield), BeamNG.drive
  (3DHeat-Ext-BeamNG), Assetto Corsa Rally (3DHeat-Ext-ACRally) and Arma
  Reforger/Enfusion (3DHeat-Ext-Reforger), moved with their history, tests and
  pages. GameFiles keeps the engine-format readers and the shared plumbing as a
  library (`pyproject.toml`, `heat3d-gamefiles`; new core modules `steam`,
  `detail`, `unrealmath`), and its game verbs run the game's tool with the same
  arguments (`external.py`), or say where to get it and exit 2.
- Documentation: a "Before you start" page, plain-words openers, a generated
  command reference, diagrams drawn from `tools/docs_diagrams.py`, a release
  checklist. `identify` prints `2 x .json` instead of `2x.json`.
- Forza `course`: the lap is matched to the game's own route (its AI line),
  and that race's own layer from the game's route definitions is placed as
  `structure:event_*` parts (barriers, tents, gantries, stands, flags); what
  the race takes away from the free-roam world is left out. A venue's own
  ground (stadium floors, festival sites), plinths and procedurally built
  bridges, which nothing places, are drawn; a venue the driving passes
  through is cut whole. Switched-on placement layers are their own `structure:layer_*`
  parts. Files say what they hold in `asset.extras`; `courses` re-exports
  older ones and keeps two courses of one name apart.
- `races`: every race an installed Forza defines, what it adds and hides,
  which venues it passes through, and whether its export is current.

## 1.0.3

- Whole maps from Unreal 5 World Partition games (`ue-maps`, `ue-map`) and
  Arma Reforger worlds (`enfusion-worlds`, `enfusion-world`).
- `cars`: every car of an installed Forza at low detail, for the viewer.
- Battlefield 6 levels (`levels`, `level`): meshes, placement, terrain,
  textures, terrain decals, navigation mesh, object variations, destructible
  parts, letter sheets.

## 1.0.0 - 1.0.2

- Course export from Forza Horizon, BeamNG.drive and Assetto Corsa Rally laps;
  archive readers for Unreal, Unity, Source 2, ForzaTech, BeamNG; update check.

## Docs

| Feature | Page |
|---|---|
| Installing, first run | [Before you start](https://holdi601.github.io/3DHeat-GameFiles/before-you-start.html) |
| Every verb and option | [Commands](https://holdi601.github.io/3DHeat-GameFiles/commands.html), [Command reference](https://holdi601.github.io/3DHeat-GameFiles/cli-reference.html) |
| `identify`, `list`, `extract`, `meshes` | [Inspecting archives](https://holdi601.github.io/3DHeat-GameFiles/inspecting-archives.html) |
| `course`, `courses`, `terrain` | [Course export](https://holdi601.github.io/3DHeat-GameFiles/course-export.html) and its Forza, BeamNG and AC Rally pages |
| `races`, a race's own layer, venues | [Commands](https://holdi601.github.io/3DHeat-GameFiles/commands.html#races), [Forza Horizon courses](https://holdi601.github.io/3DHeat-GameFiles/course-forza-horizon.html#which-race) |
| `--detail-budget` | [Levels of detail and the budget](https://holdi601.github.io/3DHeat-GameFiles/detail-budget.html) |
| `levels`, `level` (Battlefield 6) | [Battlefield 6 levels](https://holdi601.github.io/3DHeat-GameFiles/level-battlefield.html) |
| `ue-maps`, `ue-map` | [Unreal 5 maps](https://holdi601.github.io/3DHeat-GameFiles/level-unreal-world-partition.html) |
| `enfusion-worlds`, `enfusion-world` | [Arma Reforger worlds](https://holdi601.github.io/3DHeat-GameFiles/level-arma-reforger.html) |
| `cars` | [Forza cars](https://holdi601.github.io/3DHeat-GameFiles/forza-cars.html) |
| Lap files accepted | [Lap inputs](https://holdi601.github.io/3DHeat-GameFiles/lap-inputs.html) |
| The `.glb` written | [Output format](https://holdi601.github.io/3DHeat-GameFiles/output-format.html) |
| Archive formats | [Archive readers](https://holdi601.github.io/3DHeat-GameFiles/archive-readers.html) |
| Update check | [Updates](https://holdi601.github.io/3DHeat-GameFiles/updates.html) |
| Releasing, keeping the docs right | [Maintaining](https://holdi601.github.io/3DHeat-GameFiles/maintaining.html) |
