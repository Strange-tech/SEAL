"""Verify fixed-anchor, one-joint edits using compiled URDF geometry."""

import argparse
import hashlib
import json
import math
from dataclasses import dataclass
from itertools import combinations, product
from pathlib import Path

import fcl
import numpy as np
import trimesh
from scipy.spatial.transform import Rotation

from room_viewer import parse_urdf

CORNERS = np.array(list(product((-0.5, 0.5), repeat=3)))
CONTACT = 0.0001


class Rejected(ValueError):
    def __init__(self, reason, **evidence):
        super().__init__(reason)
        self.evidence = {"reason": reason, **evidence}


def transform(rotation, translation):
    matrix = np.eye(4)
    matrix[:3, :3] = rotation
    matrix[:3, 3] = translation
    return matrix


def urdf_pose(origin):
    return transform(Rotation.from_euler("xyz", origin["rpy"]).as_matrix(), origin["xyz"])


def scene_pose(center, angles):
    return transform(Rotation.from_euler("XYZ", angles, degrees=True).as_matrix(), center)


def points(matrix, xyz):
    return xyz @ matrix[:3, :3].T + matrix[:3, 3]


@dataclass
class Box:
    name: str
    center: np.ndarray
    dims: np.ndarray
    rotation: np.ndarray

    @property
    def corners(self):
        return (CORNERS * self.dims) @ self.rotation.T + self.center

    def transformed(self, matrix):
        return Box(self.name, points(matrix, self.center), self.dims, matrix[:3, :3] @ self.rotation)

    def collision_object(self):
        return fcl.CollisionObject(fcl.Box(*self.dims), fcl.Transform(self.rotation, self.center))

    def contains(self, point, tolerance=CONTACT):
        return np.all(np.abs(self.rotation.T @ (point - self.center)) <= self.dims / 2 + tolerance)


def bounds(xyz):
    return xyz.min(axis=0), xyz.max(axis=0)


class Robot:
    def __init__(self, path):
        path = Path(path).resolve()
        self.data = parse_urdf(path)
        self.root, = self.data["roots"]
        self.joints = self.data["joints"]
        self.actuated = [j for j in self.joints if j["type"] != "fixed"]
        self.shapes = {}
        self.signatures = {}
        files = {m["key"]: path.parent / m["file"] for m in self.data["meshes"]}
        mesh_cache = {}
        for link, info in self.data["links"].items():
            self.shapes[link] = []
            signatures = []
            for index, visual in enumerate(info["visuals"]):
                if "mesh_key" in visual:
                    mesh_path = files[visual["mesh_key"]]
                    if mesh_path not in mesh_cache:
                        mesh = trimesh.load(mesh_path, force="mesh", process=False)
                        mesh_cache[mesh_path] = np.asarray(mesh.vertices)
                    vertices = mesh_cache[mesh_path] * np.asarray(visual["scale"])
                    if not len(vertices) or not np.isfinite(vertices).all():
                        raise Rejected("Missing or invalid visual vertices.", link=link)
                    geometry = hashlib.sha256(np.unique(np.round(vertices, 6), axis=0).tobytes()).hexdigest()
                else:
                    p = visual["primitive"]
                    if p["type"] == "box":
                        size = p["size"]
                    elif p["type"] == "cylinder":
                        size = [2 * p["radius"], 2 * p["radius"], p["length"]]
                    else:
                        size = [2 * p["radius"]] * 3
                    vertices = CORNERS * size
                    geometry = json.dumps(p, sort_keys=True)
                lo, hi = bounds(vertices)
                frame = urdf_pose(visual["origin"])
                local = Box(f"{link}/{index}", (lo + hi) / 2, np.maximum(hi - lo, 1e-6), np.eye(3))
                self.shapes[link].append(local.transformed(frame))
                signatures.append((geometry, tuple(np.round(frame.ravel(), 6))))
            self.signatures[link] = sorted(signatures)

    def frames(self, q=0.0, root=None):
        output = {self.root: np.eye(4) if root is None else root}
        pending = list(self.joints)
        while pending:
            ready = [j for j in pending if j["parent"] in output]
            if not ready:
                raise Rejected("Disconnected URDF joint graph.")
            for joint in ready:
                frame = output[joint["parent"]] @ urdf_pose(joint["origin"])
                if joint["type"] == "revolute":
                    axis = np.array(joint["axis"], dtype=float)
                    frame = frame @ transform(Rotation.from_rotvec(axis / np.linalg.norm(axis) * q).as_matrix(), [0, 0, 0])
                elif joint["type"] == "prismatic":
                    axis = np.array(joint["axis"], dtype=float)
                    frame = frame @ transform(np.eye(3), axis / np.linalg.norm(axis) * q)
                output[joint["child"]] = frame
                pending.remove(joint)
        return output

    def world_shapes(self, frames):
        return {link: [shape.transformed(frames[link]) for shape in shapes]
                for link, shapes in self.shapes.items()}


def node_box(node):
    return Box(node["id"], np.array(node["C"]), np.array(node["D"]),
               scene_pose(node["C"], node["theta"])[:3, :3])


def probe_view(eye, frame, lo, hi, obstacles):
    eye = np.array(eye)
    normal = frame[:3, 2]
    middle = (lo + hi) / 2
    middle[2] = hi[2]
    focus = points(frame, middle)
    direction = eye - focus
    dot = float(normal @ direction / (np.linalg.norm(direction) or 1))
    angle = math.degrees(math.acos(np.clip(dot, -1, 1)))
    xs = np.linspace(lo[0] * .07 + hi[0] * .93, lo[0] * .93 + hi[0] * .07, 7)
    ys = np.linspace(lo[1] * .07 + hi[1] * .93, lo[1] * .93 + hi[1] * .07, 5)
    surface = points(frame, np.array([(x, y, hi[2]) for x, y in product(xs, ys)]))
    occluders = set()
    visible = np.ones(len(surface), dtype=bool)
    for obstacle in obstacles:
        local_eye = (eye - obstacle.center) @ obstacle.rotation
        local_ray = (surface - eye) @ obstacle.rotation
        parallel = np.abs(local_ray) < 1e-10
        outside = np.any(parallel & (np.abs(local_eye) > obstacle.dims / 2), axis=1)
        divisor = np.where(parallel, 1.0, local_ray)
        a = (-obstacle.dims / 2 - local_eye) / divisor
        b = (obstacle.dims / 2 - local_eye) / divisor
        enters = np.where(parallel, -np.inf, np.minimum(a, b)).max(axis=1)
        exits = np.where(parallel, np.inf, np.maximum(a, b)).min(axis=1)
        blocked = ~outside & (np.maximum(enters, 0) < np.minimum(exits, 0.999))
        if blocked.any():
            occluders.add(obstacle.name)
            visible &= ~blocked
    return {"eye": eye.tolist(), "focus": focus.tolist(), "angle_deg": round(angle, 4),
            "visible_fraction": round(float(visible.mean()), 4), "occluders": sorted(occluders)}


def verify(request, path):
    if request.get("kind") != "asset_edit" or request.get("schema_version") != 1:
        raise Rejected("Unsupported asset edit request.")
    original = Robot(request["source_urdf"])
    robot = Robot(path)
    feature = request["feature_link"]
    for name in request["preserve_links"]:
        if not original.signatures[name] or robot.signatures.get(name) != original.signatures[name]:
            raise Rejected("The retained link's local geometry changed.", link=name)
    for name in request["remove_links"]:
        if name in robot.shapes:
            raise Rejected("The obsolete link was not removed.", link=name)
    if len(robot.actuated) != 1 or robot.actuated[0]["type"] not in {"revolute", "prismatic"}:
        raise Rejected("The fixed-anchor verifier requires exactly one supported moving joint.")
    joint, = robot.actuated
    low, high = joint["lower"], joint["upper"]
    if not np.isfinite([low, high]).all() or not low <= 0 <= high or low == high:
        raise Rejected("The joint limits must include a valid zero pose.", joint=joint["name"])
    if np.linalg.norm(joint["axis"]) < 1e-8:
        raise Rejected("The moving joint has no valid axis.")

    anchor = request["anchor"]
    root = scene_pose(anchor["center"], anchor["theta"])
    wall = node_box(anchor["support"])
    obstacles = [node_box(n) for n in request["obstacles"]]
    zero = robot.frames()
    root_shapes = robot.shapes[robot.root]
    if not root_shapes:
        raise Rejected("The root has no mounting geometry.")
    root_points = np.concatenate([s.corners for s in root_shapes])
    if root_points[:, 2].min() < -CONTACT or root_points[:, 2].min() > 0.002:
        raise Rejected("The fixed mounting root must touch the support plane z=0 from the positive side.",
                       root_z_min=round(float(root_points[:, 2].min()), 5))
    contact_shapes = [s for s in root_shapes if s.corners[:, 2].min() <= 0.002]
    for shape in contact_shapes:
        contact = points(root, shape.corners)
        local = (contact - wall.center) @ wall.rotation
        if np.any(np.abs(local[:, :2]) > wall.dims[:2] / 2 + CONTACT):
            raise Rejected("The root's mounting footprint falls outside the support face.", kind="support")

    moving = {joint["child"]}
    for _ in robot.joints:
        moving.update(j["child"] for j in robot.joints if j["parent"] in moving)
    if feature not in moving:
        raise Rejected("The retained functional link does not move with the joint.", link=feature)
    joint_frame = zero[joint["parent"]] @ urdf_pose(joint["origin"])
    axis = joint_frame[:3, :3] @ np.array(joint["axis"], dtype=float)
    axis /= np.linalg.norm(axis)
    pivot = joint_frame[:3, 3]
    speeds = {}
    for link, shapes in robot.world_shapes(zero).items():
        for shape in shapes:
            speed = 0.0
            if link in moving:
                offsets = shape.corners - pivot
                radii = np.linalg.norm(np.cross(offsets, axis), axis=1)
                speed = float(radii.max()) if joint["type"] == "revolute" else 1.0
            speeds[shape.name] = speed

    zero_shapes = robot.world_shapes(zero)
    # Attached geometry that contains a joint origin is its designed contact pair.
    contacts = set()
    for connection in robot.joints:
        parent, child = connection["parent"], connection["child"]
        origin = (zero[parent] @ urdf_pose(connection["origin"]))[:3, 3]
        contacts.update(frozenset((a.name, b.name)) for a in zero_shapes[parent] for b in zero_shapes[child]
                        if a.contains(origin, .006) and b.contains(origin, .006))
    fixed = [(b, b.collision_object()) for b in [wall, *obstacles]]
    contact_names = {s.name for s in contact_shapes}

    def distances(q):
        shapes = robot.world_shapes(robot.frames(q, root))
        flattened = [(link, s, s.collision_object()) for link, elements in shapes.items() for s in elements]
        for link, shape, obj in flattened:
            for obstacle, other in fixed:
                if obstacle is wall and shape.name in contact_names:
                    continue
                gap = fcl.distance(obj, other, fcl.DistanceRequest(), fcl.DistanceResult())
                yield gap, speeds[shape.name], shape.name, obstacle.name
        for (first_link, first, obj), (second_link, second, other) in combinations(flattened, 2):
            if first_link == second_link or frozenset((first.name, second.name)) in contacts:
                continue
            gap = fcl.distance(obj, other, fcl.DistanceRequest(), fcl.DistanceResult())
            yield gap, speeds[first.name] + speeds[second.name], first.name, second.name

    old_feature = original.frames()[feature][:3, :3]
    lo, hi = bounds(np.concatenate([s.corners @ old_feature.T for s in original.shapes[feature]]))
    patch_to_link = transform(old_feature.T, [0, 0, 0])
    original_pose = request["original_placement"]
    original_root = scene_pose(original_pose["center"], original_pose["theta"])

    def view_at(q, view):
        frames = robot.frames(q, root)
        other_parts = [s for name, shapes in robot.world_shapes(frames).items() if name != feature for s in shapes]
        return probe_view(view["eye"], frames[feature] @ patch_to_link, lo, hi, [wall, *obstacles, *other_parts])

    def acceptable(view):
        return view["angle_deg"] <= request["view_tolerance_deg"] and view["visible_fraction"] >= request["min_visible_fraction"]

    ordinary, alternate = request["views"]
    ordinary_probe = view_at(0.0, ordinary)
    if not acceptable(ordinary_probe):
        raise Rejected("The default configuration fails its viewing goal.", kind="view",
                       joint=joint["name"], q=0.0, probe={**ordinary_probe, "node_id": ordinary["node_id"]})
    candidates = [(float(q), view_at(float(q), alternate)) for q in np.linspace(low, high, 121)]
    passing = sorted((item for item in candidates if acceptable(item[1])), key=lambda item: item[1]["angle_deg"])
    if not passing:
        best_q, best_view = min(candidates, key=lambda item: item[1]["angle_deg"])
        raise Rejected("No sampled joint goal meets the alternate viewing direction and visibility.",
                       kind="view", q=best_q, best_view={**best_view, "node_id": alternate["node_id"]},
                       joint=joint["name"], limits=[low, high])

    def certify(goal):
        stack = [(0.0, goal, 0)]
        smallest = math.inf
        while stack:
            start, end, depth = stack.pop()
            middle = (start + end) / 2
            ambiguous = None
            for gap, speed, first, second in distances(middle):
                lower_bound = gap - speed * abs(end - start) / 2
                if gap <= CONTACT or (depth >= 14 and lower_bound <= CONTACT):
                    return None, {"part": first, "other": second, "q": middle,
                                  "interval": [start, end], "distance_m": round(float(gap), 6),
                                  "unresolved": bool(gap > CONTACT)}
                if lower_bound <= CONTACT:
                    ambiguous = (first, second)
                else:
                    smallest = min(smallest, lower_bound)
            if ambiguous:
                stack.extend([(start, middle, depth + 1), (middle, end, depth + 1)])
        return smallest, None

    witness = None
    for goal, alternate_probe in passing:
        margin, failure = certify(goal)
        if failure:
            witness = failure
            continue
        before = probe_view(alternate["eye"], original.frames(0, original_root)[feature] @ patch_to_link,
                            lo, hi, [wall, *obstacles])
        path_samples = np.linspace(0.0, goal, 33).tolist()
        rest = np.concatenate([s.corners for shapes in zero_shapes.values() for s in shapes])
        bmin, bmax = bounds(rest)
        expanded = []
        padding = max(speeds.values()) * abs(goal) / (2 * (len(path_samples) - 1))
        for q in path_samples:
            expanded.extend(s.corners for shapes in robot.world_shapes(robot.frames(q)).values() for s in shapes)
        swept_min, swept_max = bounds(np.concatenate(expanded))
        swept_min -= padding
        swept_max += padding
        return {
            "status": "verified", "joint": joint["name"], "path": path_samples,
            "source_id": request["source_id"], "target_id": request["target_id"],
            "support_id": request["support_id"], "locked_ids": request["locked_ids"],
            "feature_link": feature, "min_certified_clearance_m": round(margin, 6),
            "allowed_joint_geometry_contacts": sorted(sorted(pair) for pair in contacts),
            "before": {"node_id": alternate["node_id"], **before},
            "default": {"node_id": ordinary["node_id"], **ordinary_probe},
            "after": {"node_id": alternate["node_id"], **alternate_probe},
            "rest_bbox": {"center": ((bmin + bmax) / 2).tolist(), "dims": (bmax - bmin).tolist()},
            "swept_bbox": {"center": ((swept_min + swept_max) / 2).tolist(),
                           "dims": (swept_max - swept_min).tolist()},
        }
    raise Rejected(
        "No candidate goal was connected by a certified collision-free path.",
        kind="path", witness=witness, joint=joint["name"], q=witness["q"],
        probe={**view_at(witness["q"], alternate), "node_id": alternate["node_id"]},
        method="conservative per-visual oriented boxes",
        feedback=("If a single compound visual box spans empty space, use separate visuals for the connecting "
                  "pieces of the editable assembly. Keep retained geometry unchanged."),
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("request", type=Path)
    parser.add_argument("urdf", type=Path)
    args = parser.parse_args()
    try:
        result = verify(json.loads(args.request.read_text(encoding="utf-8")), args.urdf)
    except Rejected as error:
        result = {"status": "rejected", **error.evidence}
    except (ValueError, OSError, KeyError, TypeError) as error:
        result = {"status": "unverified", "reason": str(error)}
    print(json.dumps(result, allow_nan=False))


if __name__ == "__main__":
    main()
