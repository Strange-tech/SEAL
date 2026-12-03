"""Render scene meshes from a recorded observation point without a display server."""

from pathlib import Path

import numpy as np
import trimesh
from PIL import Image
from scipy.spatial.transform import Rotation

from scene_constraints import points, scene_pose, transform, urdf_pose


def link_frames(model, inspection_joint, value):
    root = urdf_pose({"xyz": model["center"], "rpy": model["rpy"]})
    frames = {name: root for name in model["roots"]}
    joints = list(model["joints"])
    while joints:
        ready = [joint for joint in joints if joint["parent"] in frames]
        if not ready:
            raise ValueError("Cannot render a disconnected joint tree.")
        for joint in ready:
            frame = frames[joint["parent"]] @ urdf_pose(joint["origin"])
            if joint["type"] in {"revolute", "continuous", "prismatic"}:
                q = value if joint["name"] == inspection_joint else np.clip(0, joint["lower"], joint["upper"])
                axis = np.array(joint["axis"], dtype=float)
                offset = axis * q / np.linalg.norm(axis)
                if joint["type"] == "prismatic":
                    frame = frame @ transform(np.eye(3), offset)
                else:
                    frame = frame @ transform(Rotation.from_rotvec(offset).as_matrix(), np.zeros(3))
            frames[joint["child"]] = frame
            joints.remove(joint)
    return frames


def _mesh(visual, mesh_map, cache):
    if "mesh_key" in visual:
        key = visual["mesh_key"]
        if key not in cache:
            cache[key] = trimesh.load(Path(mesh_map[key]), force="mesh", process=False)
        return cache[key], np.array(visual["scale"])
    primitive = visual["primitive"]
    kind = primitive["type"]
    if kind == "box":
        mesh = trimesh.creation.box(extents=primitive["size"])
    elif kind == "cylinder":
        mesh = trimesh.creation.cylinder(primitive["radius"], primitive["length"], sections=24)
    else:
        mesh = trimesh.creation.icosphere(subdivisions=2, radius=primitive["radius"])
    return mesh, np.ones(3)


def _scene_triangles(scene, mesh_map, probe_report, editing_view):
    cache = {}
    instances = scene.get("urdfs", [])
    asset_ids = {model["result_name"] for model in instances}
    palette = {"wall": (.53, .57, .63), "ceiling": (.69, .68, .65), "floor": (.46, .46, .42)}
    for node in scene.get("layout", {}).get("nodes", []):
        if node["id"] not in asset_ids:
            mesh = trimesh.creation.box(extents=node["dims"])
            matrix = scene_pose(node["center"], node["theta"])
            yield points(matrix, mesh.vertices)[mesh.faces], palette.get(node["type"], (.59, .57, .53))
    for model in instances:
        inspecting = editing_view and model["result_name"] == probe_report["target_id"]
        joint = probe_report["joint"] if inspecting else None
        frames = link_frames(model, joint, probe_report["path"][-1])
        for name, link in model["links"].items():
            for visual in link["visuals"]:
                mesh, scale = _mesh(visual, mesh_map, cache)
                matrix = frames[name] @ urdf_pose(visual["origin"])
                yield points(matrix, np.asarray(mesh.vertices) * scale)[mesh.faces], (visual["color"] or [.68, .68, .68])[:3]


def _clip_near(triangle, near):
    if np.min(triangle[:, 2]) >= near:
        return [triangle]
    clipped = []
    for i, end in enumerate(triangle):
        start = triangle[i - 1]
        if (start[2] >= near) != (end[2] >= near):
            t = (near - start[2]) / (end[2] - start[2])
            clipped.append(start + t * (end - start))
        if end[2] >= near:
            clipped.append(end)
    return [np.array([clipped[0], clipped[i], clipped[i+1]]) for i in range(1, len(clipped)-1)]


def _paint(triangle, color, image, depth, focal):
    height, width = depth.shape
    inv_z = 1 / triangle[:, 2]
    pixels = triangle[:, :2] * inv_z[:, None] * [focal, -focal] + [width / 2, height / 2]
    start = np.maximum(np.floor(pixels.min(axis=0)).astype(int), 0)
    end = np.minimum(np.ceil(pixels.max(axis=0)).astype(int), [width-1, height-1])
    if np.any(start > end):
        return
    (ax, ay), (bx, by), (cx, cy) = pixels
    det = (by-cy)*(ax-cx)+(cx-bx)*(ay-cy)
    if abs(det) < 1e-8:
        return
    xs = np.arange(start[0], end[0]+1)[None, :] + .5
    ys = np.arange(start[1], end[1]+1)[:, None] + .5
    w0 = ((by-cy)*(xs-cx)+(cx-bx)*(ys-cy)) / det
    w1 = ((cy-ay)*(xs-cx)+(ax-cx)*(ys-cy)) / det
    w2 = 1-w0-w1
    fragment = w0*inv_z[0]+w1*inv_z[1]+w2*inv_z[2]
    rows, cols = slice(start[1], end[1]+1), slice(start[0], end[0]+1)
    surface = depth[rows, cols]
    hit = (w0 >= 0) & (w1 >= 0) & (w2 >= 0) & (fragment > surface)
    surface[hit] = fragment[hit]
    image[rows, cols][hit] = color


def render_probe(scene, mesh_map, report, mode, output):
    eye = np.array(report[mode]["eye"])
    forward = np.array(report["after"]["focus"]) - eye
    forward /= np.linalg.norm(forward)
    right = np.cross(forward, [0, 1, 0])
    right /= np.linalg.norm(right)
    up = np.cross(right, forward)
    camera = np.column_stack((right, up, forward))
    height, width = 480, 720
    focal = height / (2 * np.tan(np.radians(25)))
    frame = np.full((height, width, 3), [33, 38, 48], dtype=np.uint8)
    depth = np.zeros((height, width))
    light = np.array([-.36, .86, .36])
    near = .05
    for triangles, rgb in _scene_triangles(scene, mesh_map, report, mode == "after"):
        view = (triangles - eye) @ camera
        visible = view[:, :, 2].max(axis=1) > near
        for origin, triangle in zip(triangles[visible], view[visible]):
            normal = np.cross(origin[1]-origin[0], origin[2]-origin[0])
            length = np.linalg.norm(normal)
            if length < 1e-9:
                continue
            face = normal / length
            if face @ (eye-origin[0]) < 0:
                face = -face
            shade = .57 + .43 * max(0, face @ light)
            color = np.clip(255 * shade * np.asarray(rgb), 0, 255).astype(np.uint8)
            for part in _clip_near(triangle, near):
                _paint(part, color, frame, depth, focal)
    Image.fromarray(frame, "RGB").save(output)
