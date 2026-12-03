"""Independent verifier for this benchmark's two-link, upright, box-only URDFs."""

import math
import xml.etree.ElementTree as ET
from dataclasses import dataclass

import fcl
import numpy as np


CLEARANCE_M = 0.005


@dataclass(frozen=True)
class Box:
    name: str
    xyz: tuple
    size: tuple


def vector(value):
    return tuple(map(float, value.split()))


def rotation(yaw):
    c, s = math.cos(yaw), math.sin(yaw)
    return np.array(((c, 0., s), (0., 1., 0.), (-s, 0., c)))


def link_boxes(link):
    shapes = link.findall("collision") or link.findall("visual")
    if not shapes:
        raise ValueError("Every link must supply box geometry")
    boxes = []
    for i, shape in enumerate(shapes):
        origin = shape.find("origin")
        attributes = {} if origin is None else origin.attrib
        xyz = vector(attributes.get("xyz", "0 0 0"))
        if vector(attributes.get("rpy", "0 0 0")) != (0, 0, 0):
            raise ValueError("Fixture link boxes must have zero local RPY")
        size = vector(shape.find("geometry/box").attrib["size"])
        boxes.append(Box(f"{link.attrib['name']}:{i}", xyz, size))
    return boxes


def collision_object(box, rot, translation):
    transform = fcl.Transform(rot, translation + rot @ box.xyz)
    return fcl.CollisionObject(fcl.Box(*box.size), transform)


def verify(urdf, cabinet_x, yaw_deg, obstacles, target):
    """Check fixed collisions and the action from zero to target in SI units.

    FCL measures box separation. The maximum point speed bounds the possible
    distance drop between samples, so marginal paths receive 'unresolved'.
    """
    root = ET.parse(urdf).getroot()
    (joint,) = root.findall("joint")
    links = {link.attrib["name"]: link for link in root.findall("link")}
    fixed = link_boxes(links[joint.find("parent").attrib["link"]])
    moving = link_boxes(links[joint.find("child").attrib["link"]])
    pivot = np.array(vector(joint.find("origin").attrib["xyz"]))
    axis = np.array(vector(joint.find("axis").attrib["xyz"]))
    joint_type = joint.attrib["type"]
    if vector(joint.find("origin").get("rpy", "0 0 0")) != (0, 0, 0):
        raise ValueError("Fixture joint origin must have zero RPY")
    if joint_type == "revolute" and np.allclose(abs(axis), (0, 1, 0)):
        step_max = math.radians(0.25)
        speed = max(math.hypot(abs(b.xyz[0]) + b.size[0] / 2,
                               abs(b.xyz[2]) + b.size[2] / 2) for b in moving)
        to_display = math.degrees
        unit = "deg"
    elif joint_type == "prismatic" and np.allclose(axis, (0, 0, 1)):
        step_max = 0.001
        speed = 1.0
        to_display = float
        unit = "m"
    else:
        raise ValueError(f"Unsupported fixture joint: {joint_type}, {axis}")
    limit = joint.find("limit")
    if float(limit.attrib["lower"]) > 1e-8 or target > float(limit.attrib["upper"]) + 1e-8:
        return {"status": "blocked", "reason": "joint_limit", "unit": unit,
                "first_blocked": None, "target": to_display(target)}

    world = rotation(math.radians(yaw_deg))
    base = np.array((cabinet_x, 0., 0.))
    external = [(b.name, collision_object(b, np.eye(3), np.zeros(3))) for b in obstacles]
    shell = [(b.name, collision_object(b, world, base)) for b in fixed]
    distance_request = fcl.DistanceRequest(enable_signed_distance=False)

    def distance(a, b):
        return max(0., fcl.distance(a, b, distance_request, fcl.DistanceResult()))

    static_dist, static_pair = min(
        (distance(a, b), (a_name, b_name)) for a_name, a in shell for b_name, b in external
    )
    segments = math.ceil(target / step_max)
    samples = np.linspace(0., target, segments + 1)
    path_distances = []
    witnesses = []
    for value in samples:
        local_rot = rotation(axis[1] * value) if joint_type == "revolute" else np.eye(3)
        local_shift = axis * value if joint_type == "prismatic" else np.zeros(3)
        pose = base + world @ (pivot + local_shift)
        nearest = (math.inf, ("", ""))
        for box in moving:
            moved = collision_object(box, world @ local_rot, pose)
            for other_name, other in shell + external:
                nearest = min(nearest, (distance(moved, other), (box.name, other_name)))
        path_distances.append(nearest[0])
        witnesses.append(nearest[1])

    blocked = next((i for i, gap in enumerate(path_distances) if gap < CLEARANCE_M), None)
    conservative_gap = min(path_distances) - speed * target / (2 * segments)
    if static_dist < CLEARANCE_M:
        status, first, pair = "blocked", 0., static_pair
    elif blocked is not None:
        status, first, pair = "blocked", to_display(samples[blocked]), witnesses[blocked]
    else:
        status = "pass" if conservative_gap >= CLEARANCE_M else "unresolved"
        first, pair = None, None
    return {
        "status": status, "unit": unit, "target": to_display(target),
        "first_blocked": first, "pair": pair, "samples": len(samples),
        "endpoint_clear": min(static_dist, path_distances[0], path_distances[-1]) >= CLEARANCE_M,
        "minimum_sampled_clearance_m": min(static_dist, min(path_distances)),
        "motion_clearance_lower_bound_m": max(0., conservative_gap),
    }
