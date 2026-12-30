"""Unreal 4 legacy packages, meshes and levels, on packages built the way 4.26 cooks them."""

from __future__ import annotations

import struct

import numpy as np
import pytest

from heat3d_gamefiles.pak import PakArchive
from heat3d_gamefiles.unreal4 import ObjectRef, Package4, Packages4, SoftPath, UE4Error, _package_key
from heat3d_gamefiles.unreal4level import read_level, read_world, trs_matrix
from heat3d_gamefiles.unreal4mesh import MeshShelf4, read_skeletal_mesh4, read_static_mesh4, scan_lods

from .test_pak import build_pak
from .unreal4_fixtures import Builder, box, skeletal_mesh_package, static_mesh_package, texture_package


def mesh_builder(expand=True, unversioned=False):
    b = Builder()
    mat = b.object_import("/Game/Materials/M_Asphalt", "M_Asphalt", "MaterialInstanceConstant")
    p, f = box(200)
    p2, f2 = box(100)
    static_mesh_package(b, "SM_Road", [(p, f, [(0, 0, 6), (0, 18, 6)]), (p2[:8], f2[:12], [(0, 0, 12)])], [mat],
                        expand=expand)
    return b


def test_summary_names_imports_exports():
    uasset, uexp = mesh_builder().build()
    pkg = Package4(uasset, uexp, "AC2/Content/Track/SM_Road.uasset")
    assert pkg.version == 522 and pkg.summary.versioned
    assert pkg.summary.engine_version.startswith("4.26.2")
    assert [pkg.class_name(e) for e in pkg.exports] == ["StaticMesh"]
    assert pkg.package_name == "/Game/Track/SM_Road"
    assert pkg.object_path(1) == "/Game/Track/SM_Road.SM_Road"
    imp = next(i for i, im in enumerate(pkg.imports) if im.name == "M_Asphalt")
    assert pkg.object_path(-imp - 1) == "/Game/Materials/M_Asphalt.M_Asphalt"


def test_properties_and_static_mesh_levels():
    uasset, uexp = mesh_builder().build()
    pkg = Package4(uasset, uexp, "AC2/Content/Track/SM_Road.uasset")
    props, start = pkg.properties(pkg.exports[0])
    mats = props["StaticMaterials"]
    assert isinstance(mats[0]["MaterialInterface"], ObjectRef) and mats[0]["MaterialSlotName"] == "slot0"
    mesh = read_static_mesh4(pkg)
    assert len(mesh.lods) == 2
    assert mesh.lods[0].positions.shape == (8, 3) and mesh.lods[0].faces.shape == (12, 3)
    assert [s.triangles for s in mesh.lods[0].sections] == [6, 6]
    assert mesh.lods[0].uvs is not None
    assert mesh.materials == ["/Game/Materials/M_Asphalt.M_Asphalt"]
    assert np.allclose(mesh.bounds[1], (100, 100, 100))


def test_index_buffers_without_the_expand_flag():
    uasset, uexp = mesh_builder(expand=False).build()
    mesh = read_static_mesh4(Package4(uasset, uexp, "x.uasset"))
    assert len(mesh.lods) == 2


def test_one_file_package_and_unversioned_header():
    uasset, uexp = mesh_builder().build(split=False, unversioned=True)
    assert uexp is None
    pkg = Package4(uasset, None, "x.uasset")
    assert not pkg.summary.versioned and pkg.version == 522
    assert len(read_static_mesh4(pkg).lods) == 2


def test_not_a_package():
    with pytest.raises(UE4Error):
        Package4(b"\0" * 64)


def test_unknown_native_layout_falls_back_to_the_buffer_scan():
    b = Builder()
    p, f = box(300)
    static_mesh_package(b, "SM", [(p, f, [(0, 0, 12)])], [])
    uasset, uexp = b.build()
    # Break the walk: a socket count no mesh has.
    pkg = Package4(uasset, uexp, "x.uasset")
    props, start = pkg.properties(pkg.exports[0])
    blob = bytearray(uexp)
    at = start + 2 + 4 + 8 + 16
    blob[at : at + 4] = struct.pack("<i", 99999)
    mesh = read_static_mesh4(Package4(uasset, bytes(blob), "x.uasset"))
    assert mesh.lods[0].positions.shape == (8, 3) and len(mesh.lods[0].faces) == 12


def test_skeletal_mesh_by_buffer_shape():
    b = Builder()
    mat = b.object_import("/Game/Cars/M_Body", "M_Body", "Material")
    p, f = box(400)
    q, g = box(200)
    skeletal_mesh_package(b, "SK_Car", [(p, f), (q, g)], [mat])
    uasset, uexp = b.build()
    mesh = read_skeletal_mesh4(Package4(uasset, uexp, "x.uasset"))
    assert len(mesh.lods) == 2
    assert np.allclose(np.abs(mesh.lods[1].positions).max(), 100)
    assert mesh.lods[0].faces.shape == (12, 3)
    assert mesh.materials == ["/Game/Cars/M_Body.M_Body"]


def test_scan_ignores_noise():
    assert scan_lods(bytes(range(256)) * 8) == []


def _level_packages():
    """A map with a StaticMeshActor, a blueprint actor whose component takes its mesh from the
    blueprint, an instanced component, and a streamed sub-level; the meshes and blueprint as packages."""
    files = {}
    # the mesh
    b = mesh_builder()
    files["AC2/Content/Track/SM_Road"] = b.build()
    # the blueprint: its component template carries the mesh
    bp = Builder()
    mesh = bp.object_import("/Game/Track/SM_Road", "SM_Road")
    cls = bp.script_class("StaticMeshComponent")
    bpc = bp.export(bp.script_class("BlueprintGeneratedClass"), "BP_Barrier_C")
    bp.export(cls, "Wall_GEN_VARIABLE", bp.obj("StaticMesh", mesh) + bp.none() + struct.pack("<I", 0), outer=bpc)
    files["AC2/Content/Track/BP_Barrier"] = bp.build()

    m = Builder()
    mesh = m.object_import("/Game/Track/SM_Road", "SM_Road")
    smc = m.script_class("StaticMeshComponent")
    ism = m.script_class("HierarchicalInstancedStaticMeshComponent")
    actor_cls = m.script_class("StaticMeshActor")
    lvl = m.export(m.script_class("Level"), "PersistentLevel")
    a1 = m.export(actor_cls, "StaticMeshActor_1", outer=lvl)
    c1 = m.export(smc, "StaticMeshComponent0", outer=a1)
    m.set_data(c1, m.obj("StaticMesh", mesh) + m.vector("RelativeLocation", (1000, 0, 0))
               + m.rotator("RelativeRotation", (0, 90, 0)) + m.vector("RelativeScale3D", (2, 2, 2)) + m.none()
               + struct.pack("<I", 0))
    # blueprint actor: component leaves its mesh to the template
    bppkg = m.import_("/Script/CoreUObject", "Package", 0, "/Game/Track/BP_Barrier")
    bpclass = m.import_("/Script/Engine", "BlueprintGeneratedClass", bppkg, "BP_Barrier_C")
    tpl = m.import_("/Script/Engine", "StaticMeshComponent", bpclass, "Wall_GEN_VARIABLE")
    a2 = m.export(m.script_class("Actor"), "BP_Barrier_2", outer=lvl)
    root = m.export(smc, "DefaultSceneRoot", outer=a2)
    m.set_data(root, m.vector("RelativeLocation", (0, 500, 0)) + m.none() + struct.pack("<I", 0))
    c2 = m.export(smc, "Wall", outer=a2, template=tpl)
    m.set_data(c2, m.obj("AttachParent", root) + m.vector("RelativeLocation", (0, 0, 100)) + m.none()
               + struct.pack("<I", 0))
    # instanced
    a3 = m.export(m.script_class("InstancedFoliageActor"), "Foliage", outer=lvl)
    c3 = m.export(ism, "Grass", outer=a3)
    inst = np.stack([trs_matrix((i * 100.0, 0, 0)) for i in range(3)]).astype("<f4")
    m.set_data(c3, m.obj("StaticMesh", mesh) + m.none() + struct.pack("<I", 0) + bytes(6)
               + struct.pack("<ii", 64, 3) + inst.tobytes() + struct.pack("<ii", 4, 0))
    # streamed sub-level
    stream = m.export(m.script_class("LevelStreamingAlwaysLoaded"), "LevelStreaming_0", outer=lvl)
    tr = m.tag("Translation", "StructProperty", struct.pack("<3f", 0, 0, 50), struct_name="Vector") + m.none()
    m.set_data(stream, m.soft("WorldAsset", "/Game/Track/Sub.Sub")
               + m.tag("LevelTransform", "StructProperty", tr, struct_name="Transform") + m.none() + struct.pack("<I", 0))
    files["AC2/Content/Track/Main"] = m.build()

    s = Builder()
    mesh = s.object_import("/Game/Track/SM_Road", "SM_Road")
    lvl = s.export(s.script_class("Level"), "PersistentLevel")
    a = s.export(s.script_class("StaticMeshActor"), "A", outer=lvl)
    c = s.export(s.script_class("StaticMeshComponent"), "StaticMeshComponent0", outer=a)
    s.set_data(c, s.obj("StaticMesh", mesh) + s.vector("RelativeLocation", (0, 0, 10)) + s.none() + struct.pack("<I", 0))
    files["AC2/Content/Track/Sub"] = s.build()
    return files


class FakePackages:
    def __init__(self, files):
        self.files = {_package_key(k + ".uasset"): (k, v) for k, v in files.items()}

    def open(self, name):
        hit = self.files.get(_package_key(name))
        if hit is None:
            return None
        k, (uasset, uexp) = hit
        return Package4(uasset, uexp, k + (".umap" if k.endswith(("Main", "Sub")) else ".uasset"))


def test_level_placements_templates_instances():
    packages = FakePackages(_level_packages())
    level = read_level(packages.open("/Game/Track/Main"), packages)
    by_actor = {p.actor: p for p in level.placements}
    assert set(by_actor) == {"StaticMeshActor_1", "BP_Barrier_2", "Foliage"}
    a = by_actor["StaticMeshActor_1"]
    assert a.mesh == "/Game/Track/SM_Road.SM_Road"
    # yaw 90 turns +X to +Y; scale 2; then moved 1000 along X
    v = np.array([10, 0, 0, 1.0]) @ a.matrix
    assert np.allclose(v[:3], (1000, 20, 0), atol=1e-4)
    bp = by_actor["BP_Barrier_2"]
    assert bp.mesh == "/Game/Track/SM_Road.SM_Road"
    assert np.allclose(bp.matrix[3, :3], (0, 500, 100))
    g = by_actor["Foliage"]
    assert g.instances.shape == (3, 4, 4) and np.allclose(g.instances[2, 3, :3], (200, 0, 0))
    assert level.sublevels[0].path == "/Game/Track/Sub" and np.allclose(level.sublevels[0].matrix[3, :3], (0, 0, 50))


def test_world_folds_in_sub_levels():
    packages = FakePackages(_level_packages())
    world = read_world(packages, "/Game/Track/Main")
    assert len(world.placements) == 4
    sub = [p for p in world.placements if p.actor == "A"][0]
    assert np.allclose(sub.matrix[3, :3], (0, 0, 60))


def test_packages_out_of_a_pak(tmp_path):
    files = {}
    for k, (uasset, uexp) in _level_packages().items():
        ext = ".umap" if k.endswith(("Main", "Sub")) else ".uasset"
        files[k + ext] = uasset
        files[k + ".uexp"] = uexp
    path = tmp_path / "pakchunk0-WindowsNoEditor.pak"
    build_pak(path, files)
    packages = Packages4([PakArchive(path)])
    assert "AC2/Content/Track/Main.umap" in packages.names()
    world = read_world(packages, "/Game/Track/Main")
    assert len(world.placements) == 4
    shelf = MeshShelf4(packages)
    mesh = shelf.get(world.placements[0].mesh)
    assert mesh is not None and len(mesh.lods) == 2


def test_package_keys():
    assert _package_key("AC2/Content/Cars/X.uasset") == "/game/cars/x"
    assert _package_key("/Game/Cars/X.X") == "/game/cars/x"
    assert _package_key("/Game/Cars/X") == "/game/cars/x"
    assert isinstance(SoftPath("a"), SoftPath)


def test_bounds_and_screen_sizes_after_a_4_26_tail():
    """4.26 writes more buffer sizes, the inlined level count and a distance field flag per level between the
    last level and the bounds; the bounds are found by the screen sizes that follow them."""
    b = Builder()
    mat = b.object_import("/Game/Materials/M_Tyre", "M_Tyre", "MaterialInstanceConstant")
    p, f = box(200)
    between = struct.pack("<III", 2316, 246, 492) + struct.pack("<BI", 2, 0) + struct.pack("<II", 0, 0)
    static_mesh_package(b, "SM_Tyres", [(p, f, [(0, 0, 12)]), (p, f[:6], [(0, 0, 6)])], [mat], between=between,
                        screens=[1.0, 0.3, 0, 0, 0, 0, 0, 0])
    uasset, uexp = b.build()
    mesh = read_static_mesh4(Package4(uasset, uexp, "x.uasset"))
    assert len(mesh.lods) == 2 and mesh.lods[0].uvs is not None  # walked, not scanned
    assert np.allclose(mesh.bounds[1], (100, 100, 100))
    assert np.allclose(mesh.screen_sizes[:2], (1.0, 0.3))


def test_template_references_keep_their_own_package():
    """A component's mesh and materials inherited from a blueprint template are that package's references,
    whatever index they have in the map."""
    files = _level_packages()
    bp = Builder()
    for i in range(3):  # other imports first, so the indices differ from the map's
        bp.object_import(f"/Game/Other/Thing{i}", f"Thing{i}", "Texture2D")
    mesh = bp.object_import("/Game/Track/SM_Road", "SM_Road")
    mat = bp.object_import("/Game/Track/M_Wall", "M_Wall", "MaterialInstanceConstant")
    cls = bp.script_class("StaticMeshComponent")
    bpc = bp.export(bp.script_class("BlueprintGeneratedClass"), "BP_Barrier_C")
    bp.export(cls, "Wall_GEN_VARIABLE", bp.obj("StaticMesh", mesh) + bp.obj_array("OverrideMaterials", [mat]) + bp.none()
              + struct.pack("<I", 0), outer=bpc)
    files["AC2/Content/Track/BP_Barrier"] = bp.build()
    packages = FakePackages(files)
    level = read_level(packages.open("/Game/Track/Main"), packages)
    wall = next(p for p in level.placements if p.actor == "BP_Barrier_2")
    assert wall.mesh == "/Game/Track/SM_Road.SM_Road"
    assert wall.materials == ["/Game/Track/M_Wall.M_Wall"]


def test_texture_levels_from_the_ubulk_and_inline():
    from heat3d_gamefiles.unreal4texture import read_texture4, texture_levels

    def dxt1(w, h, rgb565):
        blocks = max(1, w // 4) * max(1, h // 4)
        return (struct.pack("<HHI", rgb565, rgb565, 0)) * blocks

    red, blue = 0xF800, 0x001F
    b = Builder()
    ubulk = texture_package(b, "T_Wall", 16, 16, [dxt1(16, 16, red), dxt1(8, 8, blue), dxt1(4, 4, blue)], in_ubulk=1)
    uasset, uexp = b.build()
    pkg = Package4(uasset, uexp, "AC2/Content/Track/T_Wall.uasset", ubulk)
    name, mips = texture_levels(pkg)
    assert name == "PF_DXT1" and [(m.width, m.height) for m in mips] == [(16, 16), (8, 8), (4, 4)]
    big = read_texture4(pkg, largest=16)
    assert big.shape == (16, 16, 4) and big[0, 0, 0] > 240 and big[0, 0, 2] < 16  # red, from the .ubulk
    small = read_texture4(pkg, largest=8)
    assert small.shape == (8, 8, 4) and small[0, 0, 2] > 240  # blue, inline
