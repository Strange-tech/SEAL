"""Offer LayoutAgent a bounded set of alternative mounting positions."""

import copy
import json
import math
import subprocess

import numpy as np

from scene_constraints import Rejected, scene_pose, verify
from subprocess_agent import LAYOUT_AGENT_DIR, LAYOUT_PYTHON


def alternative_anchors(request, tried):
    anchor = request["anchor"]
    wall = anchor["support"]
    frame = scene_pose(anchor["center"], anchor["theta"])
    rotation = frame[:3, :3]
    center = frame[:3, 3]
    # Nearby in-plane offsets in meters. The original target/eye/obstacle context stays fixed.
    offsets = [(dx, 0.0) for step in (.05, .1, .2, .35, .5, .75) for dx in (-step, step)]
    offsets += [(dx, dy) for dx in (0.0, -.2, .2) for dy in (-.12, .12, -.24, .24)]
    offers = []
    for dx, dy in sorted(offsets, key=lambda pair: math.hypot(*pair)):
        proposed = center + rotation @ [dx, dy, 0.0]
        if any(np.linalg.norm(proposed - old) < 1e-5 for old in tried):
            continue
        relative = rotation.T @ (proposed - np.array(wall["C"]))
        if np.any(np.abs(relative[:2]) >= np.array(wall["D"][:2]) / 2):
            continue
        offers.append({"id": f"anchor_{len(offers) + 1}", "center": proposed.tolist(),
                       "shift_m": round(math.hypot(dx, dy), 4)})
    return offers


def moved_request(request, center):
    changed = copy.deepcopy(request)
    previous = np.array(request["anchor"]["center"])
    changed["anchor"]["center"] = list(center)
    changed["box"]["center"] = (np.array(request["box"]["center"]) + center - previous).tolist()
    return changed


def layout_choice(feedback_path, provider, model):
    script = LAYOUT_AGENT_DIR / "anchor_retry.py"
    result = subprocess.run(
        [LAYOUT_PYTHON, str(script), str(feedback_path.resolve()), "--provider", provider, "--model", model],
        cwd=LAYOUT_AGENT_DIR, capture_output=True, text=True, timeout=90, check=False,
    )
    if result.returncode:
        raise ValueError("LayoutAgent could not select an alternate anchor: " + result.stderr[-1600:])
    return json.loads(result.stdout)


def retry_anchor(request, urdf, tried, evidence, feedback_path, *, provider, model,
                 select=layout_choice):
    verified, unverified = [], []
    for candidate in alternative_anchors(request, tried):
        try:
            report = verify(moved_request(request, candidate["center"]), urdf)
        except Rejected as error:
            if error.evidence.get("kind") in {"view", "path", "support"}:
                unverified.append({**candidate, "verified": False, "failure": error.evidence})
        else:
            verified.append({
                **candidate, "verified": True,
                "angle_deg": report["after"]["angle_deg"],
                "minimum_clearance_m": report["min_certified_clearance_m"],
            })
    offers = verified[:6] or unverified[:6]
    if not offers:
        raise Rejected("No alternate wall anchors were available for this failure.", kind="layout_retry")
    feedback = {
        "instruction": request["instruction"], "support_id": request["support_id"],
        "locked_ids": request["locked_ids"], "previous_anchor": request["anchor"]["center"],
        "view_references": request["views"], "failure": evidence, "candidates": offers,
    }
    feedback_path.write_text(json.dumps(feedback, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    decision = select(feedback_path, provider, model)
    chosen = next((item for item in offers if item["id"] == decision.get("candidate_id")), None)
    if chosen is None:
        raise ValueError("LayoutAgent selected an anchor outside the offered set.")
    return moved_request(request, chosen["center"]), decision, chosen["verified"]
