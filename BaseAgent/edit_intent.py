"""Resolve a structural edit into references and geometric constraints."""

import json
import math

import numpy as np
from scipy.spatial.transform import Rotation

from provider import Provider
from room_viewer import parse_urdf, resolve_urdf


def node_rotation(node):
    return Rotation.from_euler("XYZ", node["theta"], degrees=True).as_matrix()


def viewing_eye(node, anchor, floor_y, mode):
    eye = np.array(node["C"], dtype=float)
    # Representative seated eye height, shared across all scenes in this mode.
    eye[1] = floor_y + 1.17
    if mode == "near_side":
        direction = np.array(anchor) - eye
        direction[1] = 0
        direction /= np.linalg.norm(direction) or 1
        rotation = node_rotation(node)
        local = rotation.T @ direction
        reaches = [node["D"][i] / (2 * abs(local[i])) for i in (0, 2) if abs(local[i]) > 1e-8]
        if reaches:
            eye += direction * (min(reaches) + 0.42)
    return eye.tolist()


def plan_edit(task, original, edited, placements, provider_name, model):
    before = {node["id"]: node for node in original["nodes"]}
    after = {node["id"]: node for node in edited["nodes"]}
    assets = {}
    for placement in placements:
        urdf_path = resolve_urdf(placement["asset_dir"])
        if urdf_path is not None:
            robot = parse_urdf(urdf_path)
            assets[placement["node_id"]] = (placement, urdf_path, sorted(robot["links"]))
    inventory = [{"id": key, "links": links} for key, (_, _, links) in assets.items()]
    supporters = {}
    for edge in edited["edges"]:
        if edge["type"] == "supports":
            supporters.setdefault(edge["src"], []).append(edge["dst"])
    routes = {}
    for node_id, node in after.items():
        if node["type"] != "object":
            continue
        chain = [node_id]
        while len(supporters.get(chain[-1], ())) == 1:
            parent, = supporters[chain[-1]]
            if parent in chain:
                break
            chain.append(parent)
            if parent in before and before[parent]["type"] == "wall":
                routes[node_id] = chain
                break
            if parent in before or after[parent]["type"] != "object":
                break
    if not routes:
        raise ValueError("The proposed layout contains no supported wall attachment.")
    removed_assets = sorted(assets.keys() - after.keys())
    source_options = removed_assets or sorted(assets)
    # Prefer the leaf on a support chain when the layout proposed separate component nodes.
    component_ids = {part for route in routes.values() for part in route[1:-1]}
    targets = sorted(routes.keys() - component_ids)
    properties = {
        "source_id": {"type": "string", "enum": source_options},
        "target_id": {"type": "string", "enum": targets},
        "support_id": {"type": "string", "enum": sorted({routes[key][-1] for key in targets})},
        "preserve_links": {"type": "array", "items": {"type": "string"}},
        "remove_links": {"type": "array", "items": {"type": "string"}},
        "feature_link": {"type": "string"},
        "locked_ids": {"type": "array", "items": {"type": "string"}},
        "allow_anchor_retry": {"type": "boolean"},
        "description": {"type": "string"},
        "views": {"type": "array", "items": {
            "type": "object",
            "properties": {
                "node_id": {"type": "string", "enum": sorted(assets)},
                "mode": {"type": "string", "enum": ["center", "near_side"]},
            },
            "required": ["node_id", "mode"],
        }},
    }
    tool = {"type": "function", "function": {
        "name": "plan_asset_edit",
        "description": "Bind one existing asset to its edited scene node and specify its functional requirements.",
        "parameters": {"type": "object", "properties": properties, "required": list(properties)},
    }}
    context = {
        "instruction": task, "original_assets": inventory,
        "original_layout": original, "proposed_layout": edited,
        "candidate_support_chains": {key: routes[key] for key in targets},
    }
    system = (
        "Call plan_asset_edit exactly once. Bind the existing instance being changed to its proposed node, "
        "even if the node ID changed. Use exact existing IDs and original link names. Identify unchanged "
        "functional geometry to preserve and obsolete links to remove. Choose a feature_link among "
        "preserved links representing the functional front. Use the wall at the end of the candidate support chain. "
        "List explicit user locks. Set allow_anchor_retry to false if the user locks the mounting point, "
        "otherwise allow changes along the same support within the stated bounds. "
        "For changes involving facing a viewer, give two views in order: "
        "the ordinary/default viewing location, then the requested alternate location. Use center for "
        "an actual seating node and near_side for a table or other surface around which someone sits. "
        "Use an empty views list if the task has no such pair. Write a rich natural-language asset edit "
        "description using the user request and scene, including what to keep, replace and make usable. "
        "Keep IDs and physical dimensions out of prose where possible; they are supplied separately."
    )
    provider = Provider(provider_name, model=model)
    answer = provider.send([
        {"role": "system", "content": system},
        {"role": "user", "content": json.dumps(context, ensure_ascii=False)},
    ], [tool])
    calls = answer["choices"][0]["message"].get("tool_calls") or []
    if len(calls) != 1 or calls[0]["function"]["name"] != "plan_asset_edit":
        raise ValueError("The edit planner did not select one existing asset.")
    plan = json.loads(calls[0]["function"]["arguments"])
    if set(plan) != set(properties):
        raise ValueError("The edit planner returned an incomplete plan.")
    source_id, target_id, support_id = (plan[key] for key in ("source_id", "target_id", "support_id"))
    if source_id not in source_options or target_id not in targets or support_id not in before:
        raise ValueError(f"The edit plan references an unknown asset, target or support: {source_id!r}, {target_id!r}, {support_id!r}.")
    if target_id in before and target_id != source_id:
        raise ValueError("The edited asset would overwrite a different existing instance.")
    if after[target_id]["type"] != "object" or before[support_id]["type"] != "wall":
        raise ValueError("Fixed-anchor edits currently support objects mounted on walls.")
    route = routes[target_id]
    if route[-1] != support_id:
        raise ValueError("The edit plan and proposed layout disagree about the support.")
    placement, source_urdf, links = assets[source_id]
    retained = set(plan["preserve_links"])
    removed = set(plan["remove_links"])
    if (not retained or not removed or retained & removed or
            not (retained | removed) <= set(links) or plan["feature_link"] not in retained):
        raise ValueError("The required retained/removed links do not match the original asset.")
    if any(key not in before or key == source_id for key in plan["locked_ids"]):
        raise ValueError("The plan cannot satisfy the requested object lock.")
    if not isinstance(plan["allow_anchor_retry"], bool):
        raise ValueError("The mounting point mobility must be a boolean.")
    if len(plan["views"]) != 2 or plan["views"][0]["node_id"] == plan["views"][1]["node_id"]:
        raise ValueError("This editor needs two distinct viewing references for a directed motion.")

    wall = before[support_id]
    rotation = node_rotation(wall)
    normal = rotation[:, 2]
    face = np.array(wall["C"]) + normal * wall["D"][2] / 2
    desired = np.array(after[route[-2]]["C"])
    anchor = desired - normal * np.dot(desired - face, normal)
    local_anchor = rotation.T @ (anchor - np.array(wall["C"]))
    if any(abs(local_anchor[i]) >= wall["D"][i] / 2 for i in (0, 1)):
        raise ValueError("The proposed mounting point lies outside the support face.")
    floor = next((n for n in before.values() if n["type"] == "floor"), None)
    floor_y = floor["C"][1] + floor["D"][1] / 2 if floor else 0
    views = []
    for view in plan["views"]:
        node_id, mode = view["node_id"], view["mode"]
        if node_id not in before or node_id == source_id or mode not in {"center", "near_side"}:
            raise ValueError("The edit plan contains an invalid viewer location.")
        views.append({**view, "eye": viewing_eye(before[node_id], anchor, floor_y, mode)})
    if not isinstance(plan["description"], str) or not plan["description"].strip():
        raise ValueError("The edit plan needs a non-empty asset description.")
    return {
        "schema_version": 1, "kind": "asset_edit",
        "instruction": task, **plan,
        "object_id": target_id, "label": plan["description"],
        "source_urdf": str(source_urdf),
        "source_record": placement["asset_dir"].rstrip("/").rsplit("/", 1)[-1],
        "original_placement": placement,
        "box": {"center": after[target_id]["C"], "dims": after[target_id]["D"],
                "rpy": [math.radians(angle) for angle in after[target_id]["theta"]]},
        "anchor": {"center": anchor.tolist(), "theta": wall["theta"], "support": wall},
        "layout_components": route[1:-1],
        "obstacles": [n for n in original["nodes"] if n["id"] not in {source_id, support_id}],
        "views": views,
        "view_tolerance_deg": 10.0, "min_visible_fraction": 0.9,
    }
