"""
A level's repeated models as placed kinds in the game's own levels of detail (placedkinds.py). Made-up models only.
"""

from __future__ import annotations

import math

import numpy as np
import pytest

from heat3d_gamefiles import lodcells as L
from heat3d_gamefiles.glb import Part, write_glb
from heat3d_gamefiles.placedkinds import Kind, Surface, add_placed_kinds, distance_of_pixels, distance_of_screen_size, worth_placing

BRICK = np.full((8, 8, 3), (150, 70, 50), np.uint8)


def _grid(n, y=0.0):
    """A square plate of 2 x n x n triangles, 10 across, its corner at (100, y, 100): modelled far from its origin."""
    g = np.arange(n + 1) / n * 10.0 + 100.0
    x, z = np.meshgrid(g, g, indexing="ij")
    p = np.stack([x.ravel(), np.full(x.size, y), z.ravel()], axis=1)
    a = (np.arange(n)[:, None] * (n + 1) + np.arange(n)[None, :]).ravel()
    f = np.concatenate([np.stack([a, a + 1, a + n + 2], 1), np.stack([a, a + n + 2, a + n + 1], 1)])
    return p, f, p[:, [0, 2]] / 2.0


def _model(n, texture=BRICK):
    p, f, uv = _grid(n)
    q, g, _ = _grid(1, 3.0)
    return [Surface(p, f, uvs=uv, texture=texture), Surface(q, g, colour=(0.2, 0.4, 0.6))]


def _matrix(at, scale=1.0, turn=0.0):
    m = np.eye(4)
    c, s = math.cos(turn), math.sin(turn)
    m[:3, :3] = np.array([[c, 0, -s], [0, 1, 0], [s, 0, c]]) * scale
    m[3, :3] = at
    return m


@pytest.fixture()
def level(tmp_path):
    p = np.array([[0, 0, 0], [500, 0, 0], [500, 0, 500], [0, 0, 500]], np.float64)
    path = tmp_path / "level.glb"
    write_glb(path, p, parts=[Part("ground:terrain", np.array([[0, 2, 1], [0, 3, 2]]), colour=(0.4, 0.5, 0.3))])
    return path


def _corners(doc, binary, node, mesh, copy):
    """A shape's corners as the viewer places them: the exact rows of the copy."""
    at = node["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]
    rows = np.stack([L._raw(doc, binary, at[f"_ROW{r}"])[copy] for r in range(3)])
    out = []
    for p in doc["meshes"][mesh]["primitives"]:
        v = L._raw(doc, binary, p["attributes"]["POSITION"]).astype(np.float64)
        tri = L._raw(doc, binary, p["indices"]).reshape(-1)
        out.append((v @ rows[:, :3].T + rows[:, 3])[tri])
    return np.concatenate(out)


def test_every_copy_stands_where_the_game_has_it_in_every_level(level):
    before, _ = L.read_glb(level)
    places = np.stack([_matrix((10, 2, 30)), _matrix((200, 0, 40), turn=1.1), _matrix((-50, 1, 90), scale=1.2)])
    models = [_model(8), _model(4), _model(1)]
    st = add_placed_kinds(level, [Kind("plate", models, places, [50.0, 200.0], ["lod0", "lod1", "lod2"], family="buildings")], map_name="made")
    assert st == {"kinds": 1, "copies": 3, "triangles": 3 * (128 + 2), "unique": 130 + 34 + 4}
    doc, b = L.read_glb(level)
    assert doc["nodes"][0] == before["nodes"][0]
    node = doc["nodes"][-1]
    assert node["name"] == "props:made plate" and len(doc["nodes"]) - 1 in doc["scenes"][0]["nodes"]
    x = node["extras"]
    assert x["drawAs"] == "structure" and x["family"] == "buildings" and x["levels"] == ["lod0", "lod1", "lod2"]
    assert x["lodDistances"] == [50.0, 200.0] and "lodSource" not in x
    for i, mesh in enumerate([node["mesh"], *x["lods"]]):
        assert x["triangles"][i] == sum(len(s.faces) for s in models[i])
        for copy, m in enumerate(places):
            want = np.concatenate([(s.positions @ m[:3, :3] + m[3, :3])[s.faces.reshape(-1)] for s in models[i]])
            assert np.abs(_corners(doc, b, node, mesh, copy) - want).max() < 1e-3
    # A copy's own point is its foot, not the origin its model was made round, 140 off.
    at = L._raw(doc, b, node["extensions"]["EXT_mesh_gpu_instancing"]["attributes"]["TRANSLATION"])
    assert np.allclose(at[0], [115, 2, 135], atol=1e-3)


def test_an_image_is_written_once_and_repeats(level):
    one = np.eye(4)[None]
    add_placed_kinds(level, [Kind("a", [_model(8), _model(1)], one), Kind("b", [_model(4), _model(1)], one)])
    doc, _ = L.read_glb(level)
    assert len(doc["images"]) == 1
    assert doc["samplers"][doc["textures"][0]["sampler"]]["wrapS"] == 10497
    assert len(doc["materials"]) == 1 + 2  # the ground's, the image's, the plain one
    assert all("lodDistances" not in n["extras"] for n in doc["nodes"][1:])


def test_an_image_the_level_has_is_not_written_again(tmp_path):
    path = tmp_path / "level.glb"
    p, f, uv = _grid(1)
    write_glb(path, p, parts=[Part("structure:wall", f, texture=BRICK)], uvs=uv / uv.max())
    add_placed_kinds(path, [Kind("a", [_model(4)], np.eye(4)[None])])
    doc, _ = L.read_glb(path)
    assert len(doc["images"]) == 1 and [t["source"] for t in doc["textures"]] == [0, 0]
    assert [doc["samplers"][t["sampler"]]["wrapS"] for t in doc["textures"]] == [33071, 10497]


def test_a_tint_a_corner_multiplies_the_image(level):
    p, f, uv = _grid(2)
    tints = np.linspace(0, 1, len(p) * 3).reshape(-1, 3)
    add_placed_kinds(level, [Kind("a", [[Surface(p, f, uvs=uv, texture=BRICK, tints=tints), Surface(p, f, uvs=uv, texture=BRICK)]], np.eye(4)[None])])
    doc, b = L.read_glb(level)
    tinted, plain = doc["meshes"][-1]["primitives"]
    assert doc["materials"][tinted["material"]]["extras"] == {"tintByVertexColor": True}
    assert "extras" not in doc["materials"][plain["material"]] and "COLOR_0" not in plain["attributes"]
    got = L._raw(doc, b, tinted["attributes"]["COLOR_0"])[:, :3]
    assert np.abs(got / 255.0 - tints).max() < 0.003
    assert len(doc["images"]) == 1


def test_a_big_copy_keeps_its_shape_further_out(level):
    places = np.stack([_matrix((0, 0, 0)), _matrix((9, 0, 0), scale=1.1), _matrix((50, 0, 0), scale=4.0)])
    st = add_placed_kinds(level, [Kind("rock", [_model(8), _model(1)], places, [100.0])])
    assert st["kinds"] == 2 and st["copies"] == 3 and st["unique"] == 134  # the shapes once
    doc, _ = L.read_glb(level)
    small, big = (n for n in doc["nodes"] if "extras" in n)
    assert small["mesh"] == big["mesh"]
    assert small["extras"]["lodDistances"] == [105.0] and big["extras"]["lodDistances"] == [400.0]


def test_distances_rise_and_an_empty_shape_ends_the_list(level):
    nothing = [Surface(np.zeros((0, 3)), np.zeros((0, 3), np.int64), colour=(1, 1, 1))]
    add_placed_kinds(level, [Kind("a", [_model(8), _model(4), _model(1), nothing], np.eye(4)[None], [80.0, 20.0, 500.0])])
    doc, _ = L.read_glb(level)
    x = doc["nodes"][-1]["extras"]
    assert len(x["lods"]) == 2 and x["lodDistances"] == [80.0, 80.8]


def test_a_kinds_own_extras_go_to_its_nodes(level):
    add_placed_kinds(level, [Kind("a", [_model(4)], np.eye(4)[None], extras={"destructible": True, "kind": "not this"})])
    doc, _ = L.read_glb(level)
    x = doc["nodes"][-1]["extras"]
    assert x["destructible"] is True and x["kind"] == "a" and x["count"] == 1


def test_too_big_a_file_is_not_written(level):
    before = level.read_bytes()
    with pytest.raises(ValueError, match="grow past"):
        add_placed_kinds(level, [Kind("a", [_model(8)], np.eye(4)[None])], max_bytes=1000)
    assert level.read_bytes() == before
    assert add_placed_kinds(level, []) == {"kinds": 0, "copies": 0, "triangles": 0, "unique": 0}
    assert level.read_bytes() == before


def test_the_detail_steps_cut_only_what_is_left_baked(tmp_path):
    path = tmp_path / "level.glb"
    p, f, _ = _grid(16)
    write_glb(path, p, parts=[Part("structure:hall", f, colour=(0.4, 0.5, 0.3))])
    add_placed_kinds(path, [Kind("a", [_model(8), _model(1)], np.eye(4)[None], [50.0])])
    before, b0 = L.read_glb(path)
    st = L.add_lod_steps(path, min_triangles=100)
    doc, b1 = L.read_glb(path)
    assert st["cells"] == 1 and st["triangles"] == len(f)
    was, now = (next(n for n in d["nodes"] if n.get("extras", {}).get("kind") == "a") for d in (before, doc))
    for i in range(2):
        old, new = ([was["mesh"], *was["extras"]["lods"]][i], [now["mesh"], *now["extras"]["lods"]][i])
        assert np.array_equal(_corners(before, b0, was, old, 0), _corners(doc, b1, now, new, 0))


def test_the_games_measures_as_distances():
    # 1080 pixels over 60 degrees: a radius of 1 fills half the height at 1.732.
    assert distance_of_pixels(1.0, 540.0) == pytest.approx(math.sqrt(3))
    assert distance_of_screen_size(1.0, 1.0) == pytest.approx(math.sqrt(3))
    assert distance_of_pixels(2.0, 50.0) == pytest.approx(2 * distance_of_pixels(1.0, 50.0))
    assert worth_placing(2, [2000, 300]) and worth_placing(20, [200]) and not worth_placing(2, [2000]) and not worth_placing(10, [200, 20])
