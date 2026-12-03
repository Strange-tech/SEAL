"""Build cabinet fixtures and record native SEAL checks and bounded references."""

import argparse
from dataclasses import asdict, dataclass, replace
import hashlib
import itertools
import json
import math
from pathlib import Path
import platform
import subprocess
import sys
from importlib.metadata import version

from verify_motion import Box, CLEARANCE_M, verify

HERE = Path(__file__).resolve().parent
ROOT = HERE.parents[2]
sys.path.insert(0, str(ROOT / "ArtiAgent"))
from sdk import ArticulatedObject, Box as AssetBox, MotionLimits, Origin
from sdk._core.v0.swept_bounding_box import joint_range_bounding_box


DOOR_GOAL = math.pi / 2
DRAWER_GOAL = 0.35
SHELL = (
    Box("left_side", (-.39, .45, 0.), (.02, .86, .55)),
    Box("right_side", (.39, .45, 0.), (.02, .86, .55)),
    Box("top", (0., .89, 0.), (.80, .02, .55)),
    Box("bottom", (0., .01, 0.), (.80, .02, .55)),
    Box("back", (0., .45, -.265), (.76, .86, .02)),
)
MODULES = {
    "door_right": ("revolute", (.37, .45, .30), (0., 1., 0.),
                   Box("panel", (-.37, 0., 0.), (.74, .70, .02)), DOOR_GOAL),
    "door_left": ("revolute", (-.37, .45, .30), (0., -1., 0.),
                  Box("panel", (.37, 0., 0.), (.74, .70, .02)), DOOR_GOAL),
    "drawer_center": ("prismatic", (0., .45, .10), (0., 0., 1.),
                      Box("drawer", (0., 0., 0.), (.32, .20, .30)), DRAWER_GOAL),
    "drawer_left": ("prismatic", (-.10, .45, .10), (0., 0., 1.),
                    Box("drawer", (0., 0., 0.), (.32, .20, .30)), DRAWER_GOAL),
}


@dataclass(frozen=True)
class Case:
    id: str
    direction: str
    request: str
    modules: tuple
    cabinet_offsets_cm: tuple
    obstacle_offsets_cm: tuple
    obstacles: tuple
    target: float
    expected: str
    movable: str = ""


RIGHT_JAMB = Box("right_jamb", (.33, .45, .64), (.04, .90, .04))
LEFT_JAMB = Box("left_jamb", (-.33, .45, .64), (.04, .90, .04))
SIDE_WALL = Box("side_wall", (.47, .55, .16), (.06, 1.1, 1.0))
BACK_WALL = Box("back_wall", (0., .55, -.35), (.86, 1.1, .06))
STOOL = Box("stool", (.10, .30, .46), (.10, .60, .10))
FIXED_TABLE = Box("table", (.05, .30, .46), (.10, .60, .10))
WIDE_TABLE = replace(FIXED_TABLE, size=(.5, .60, .10))

CASES = (
    Case("L2A-01", "layout → asset", "Keep the cabinet at the corner and open its door to 90°.",
         ("door_right", "door_left"), (0,), (0,), (RIGHT_JAMB, SIDE_WALL, BACK_WALL),
         DOOR_GOAL, "pass"),
    Case("L2A-02", "layout → asset", "Keep the cabinet and both jambs fixed. Open door to 90°.",
         ("door_right", "door_left"), (0,), (0,), (RIGHT_JAMB, LEFT_JAMB, SIDE_WALL, BACK_WALL),
         DOOR_GOAL, "infeasible"),
    Case("A2L-01", "asset → layout", "Install the locked 35 cm drawer. Move only the stool.",
         ("drawer_center",), (0,), tuple(range(0, 26, 2)), (STOOL, BACK_WALL),
         DRAWER_GOAL, "pass", "stool"),
    Case("A2L-02", "asset → layout", "Install the locked 35 cm drawer. Stool movement is bounded to 6 cm.",
         ("drawer_center",), (0,), (0, 2, 4, 6), (STOOL, BACK_WALL),
         DRAWER_GOAL, "infeasible", "stool"),
    Case("BOTH-01", "both", "Fully open the drawer. Keep the table fixed.",
         ("drawer_center", "drawer_left"), (0, -2, -4, -6, -8, -10), (0,),
         (FIXED_TABLE, BACK_WALL), DRAWER_GOAL, "pass"),
    Case("BOTH-02", "both", "Fully open the drawer. Keep the wide table fixed.",
         ("drawer_center", "drawer_left"), (0, -2, -4, -6, -8, -10), (0,),
         (WIDE_TABLE, BACK_WALL), DRAWER_GOAL, "infeasible"),
)


def add_box(part, box):
    part.visual(AssetBox(box.size), name=box.name, origin=Origin(xyz=box.xyz))


def build_asset(name, directory):
    joint_type, pivot, axis, moving, limit = MODULES[name]
    asset = ArticulatedObject(name="cabinet_" + name)
    body = asset.part("cabinet")
    moving_link = asset.part("moving")
    for box in SHELL:
        add_box(body, box)
    add_box(moving_link, moving)
    asset.articulation(
        "open", joint_type, parent=body, child=moving_link,
        origin=Origin(xyz=pivot), axis=axis,
        motion_limits=MotionLimits(lower=0., upper=limit, effort=10., velocity=1.),
    )
    path = directory / f"{name}.urdf"
    path.write_text(asset.to_urdf(), encoding="utf-8")
    rest_center, rest_dims = joint_range_bounding_box(asset, samples=1)
    sweep_center, sweep_dims = joint_range_bounding_box(asset)
    bboxes = [{"node_ids": ["cabinet"],
               "rest": {"center": list(rest_center), "dims": list(rest_dims)},
               "swept": {"center": list(sweep_center), "dims": list(sweep_dims)}}]
    return path, bboxes


def scene_node(box, node_type):
    return {"id": box.name, "type": node_type, "C": list(box.xyz), "D": list(box.size),
            "theta": [0., 0., 0.]}


def placed_obstacles(case, dx_cm):
    return [
        replace(b, xyz=(b.xyz[0] + dx_cm / 100, *b.xyz[1:]))
        if b.name == case.movable else b for b in case.obstacles
    ]


def native_scene(case, bboxes, cabinet_dx_cm=0, obstacle_dx_cm=0):
    rest = bboxes[0]["rest"]
    x, y, z = rest["center"]
    return {
        "schema_version": 1, "edges": [],
        "nodes": [
            scene_node(Box("floor", (0., -.05, 0.), (4., .1, 4.)), "floor"),
            scene_node(Box("cabinet", (x + cabinet_dx_cm / 100, y, z), rest["dims"]), "object"),
            *(scene_node(b, "wall" if b.name.endswith(("wall", "jamb")) else "object")
              for b in placed_obstacles(case, obstacle_dx_cm)),
        ],
    }


def run_reference(case, assets):
    candidates = []
    for module, cabinet_cm, obstacle_cm in itertools.product(
        case.modules, case.cabinet_offsets_cm, case.obstacle_offsets_cm
    ):
        obstacles = placed_obstacles(case, obstacle_cm)
        asset_changed = module != case.modules[0]
        checks = verify(assets[module][0], cabinet_cm / 100, 0., obstacles, case.target)
        candidates.append({
            "module": module, "cabinet_dx_cm": cabinet_cm, "obstacle_dx_cm": obstacle_cm,
            "asset_changed": asset_changed, "motion": checks,
        })

    def summarize(group):
        passed = [c for c in group if c["motion"]["status"] == "pass"]
        best = min(passed, default=None, key=lambda c: (
            int(bool(c["asset_changed"] or c["cabinet_dx_cm"])) + int(bool(c["obstacle_dx_cm"])),
            abs(c["cabinet_dx_cm"]) + abs(c["obstacle_dx_cm"]), c["asset_changed"]
        ))
        status = ("pass" if best else "unresolved" if
                  any(c["motion"]["status"] == "unresolved" for c in group) else "infeasible")
        return {"status": status, "candidate_count": len(group), "best": best}

    return {
        "seed": candidates[0]["motion"], "candidates": candidates,
        "asset_only": summarize([c for c in candidates if not c["cabinet_dx_cm"] and not c["obstacle_dx_cm"]]),
        "layout_only": summarize([c for c in candidates if not c["asset_changed"]]),
        "full_domain": summarize(candidates),
    }


def sha256(path):
    return hashlib.sha256(path.read_bytes()).hexdigest()


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--out", type=Path, default=ROOT / "BaseAgent/output/siggraph_cabinet")
    args = parser.parse_args()
    args.out.mkdir(parents=True, exist_ok=True)
    assets = {name: build_asset(name, args.out) for name in MODULES}
    native_inputs = []
    records = {}
    for case in CASES:
        bboxes = assets[case.modules[0]][1]
        graph = native_scene(case, bboxes)
        native_inputs.append((case.id, graph, bboxes))
        reference = run_reference(case, assets)
        record = {"case": asdict(case), "native_seed_scene": graph,
                  "native_bboxes": bboxes, "reference": reference}
        best = reference["full_domain"]["best"]
        if best:
            repaired_boxes = assets[best["module"]][1]
            repaired_scene = native_scene(
                case, repaired_boxes, best["cabinet_dx_cm"], best["obstacle_dx_cm"]
            )
            native_inputs.append((case.id + ":reference", repaired_scene, repaired_boxes))
        records[case.id] = record

    native_proc = subprocess.run(
        [sys.executable, str(HERE / "layout_native.py")], input=json.dumps(native_inputs),
        text=True, capture_output=True, check=False,
    )
    if native_proc.returncode:
        raise RuntimeError(native_proc.stderr)
    native_results = json.loads(native_proc.stdout)
    for case in CASES:
        record = records[case.id]
        record["native"] = native_results[case.id]
        record["native_on_reference"] = native_results.get(case.id + ":reference")

    source_paths = (
        HERE / "run.py", HERE / "verify_motion.py", HERE / "layout_native.py",
        ROOT / "LayoutAgent/main.py", ROOT / "LayoutAgent/tools/compile.py",
        ROOT / "LayoutAgent/sdk/validation.py", ROOT / "LayoutAgent/sdk/geometry.py",
        ROOT / "ArtiAgent/sdk/_core/v0/articulated_object.py",
        ROOT / "ArtiAgent/sdk/_core/v0/_urdf_export.py",
        ROOT / "ArtiAgent/sdk/_core/v0/swept_bounding_box.py",
        ROOT / "ArtiAgent/sdk/_core/v0/geometry_qc.py",
    )
    results = {
        "source_head": subprocess.check_output(["git", "rev-parse", "HEAD"], text=True, cwd=ROOT).strip(),
        "source_sha256": {str(p.relative_to(ROOT)): sha256(p) for p in source_paths},
        "python": platform.python_version(), "clearance_m": CLEARANCE_M,
        "packages": {package: version(package) for package in ("numpy", "python-fcl")},
        "urdf_sha256": {name: sha256(path) for name, (path, _) in assets.items()},
        "cases": records,
    }
    path = args.out / "results.json"
    path.write_text(json.dumps(results, indent=2, ensure_ascii=False, allow_nan=False) + "\n", encoding="utf-8")
    for case in CASES:
        record = records[case.id]
        reference = record["reference"]
        print(case.id, "native", *(record["native"][n]["accepted"] for n in ("static", "swept")),
              "seed", reference["seed"]["status"], reference["seed"].get("first_blocked"),
              "asset/layout/full", *(reference[n]["status"] for n in ("asset_only", "layout_only", "full_domain")))
    mismatches = [case.id for case in CASES
                  if records[case.id]["reference"]["full_domain"]["status"] != case.expected]
    if mismatches:
        raise SystemExit("Fixture outcome mismatch: " + ", ".join(mismatches))
    assert records["L2A-01"]["reference"]["seed"]["endpoint_clear"]
    joint = records["BOTH-01"]["reference"]
    assert joint["asset_only"]["status"] == joint["layout_only"]["status"] == "infeasible"
    assert joint["full_domain"]["best"]["asset_changed"] and joint["full_domain"]["best"]["cabinet_dx_cm"]
    print(path)


if __name__ == "__main__":
    main()
