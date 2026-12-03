"""Apply a verified edit of one existing asset to a frozen room context."""

import json

from anchor_retry import layout_choice, retry_anchor
from contract.contract import validate_asset_edit_request
from edit_intent import plan_edit
from room_viewer import resolve_urdf
from scene_constraints import Rejected, points, scene_pose, verify
from subprocess_agent import run_arti_agent
from visual_feedback import capture_probe, review_views


def _write(path, value):
    path.write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")


def _generate(request, stage, index, provider, model):
    errors = validate_asset_edit_request(request)
    if errors:
        raise ValueError("Invalid asset editing request: " + "; ".join(errors))
    request_path = stage / f"attempt-{index}-request.json"
    _write(request_path, request)
    result = run_arti_agent(
        request["description"], emit_result=str(stage / f"attempt-{index}-asset.json"), box=request["box"],
        edit_record_id=request["source_record"], placement_request=str(request_path),
        provider=provider, model=model,
    )
    if not result.get("ok") or result.get("contract_errors"):
        raise ValueError("The edited asset was not exported: " + str(result.get("contract_errors") or result.get("error")))
    return result["result"]


def _assemble(request, asset, original, edited, placements, report=None):
    target, source, support = (request[k] for k in ("target_id", "source_id", "support_id"))
    anchor = request["anchor"]
    root = scene_pose(anchor["center"], anchor["theta"])
    proposed = next(node for node in edited["nodes"] if node["id"] == target)
    new_node = {**proposed, "C": request["box"]["center"], "theta": anchor["theta"]}
    if report:
        rest, sweep = report["rest_bbox"], report["swept_bbox"]
        swept = {"center": points(root, sweep["center"]).round(6).tolist(),
                 "dims": [round(v, 6) for v in sweep["dims"]]}
        new_node.update(C=points(root, rest["center"]).round(6).tolist(),
                        D=[round(v, 6) for v in rest["dims"]], swept_bbox=swept)
    nodes = [new_node if node["id"] == source else node for node in original["nodes"]]
    edges = [edge for edge in original["edges"] if source not in (edge["src"], edge["dst"])]
    edges.append({"type": "supports", "src": target, "dst": support})
    new_placement = {"node_id": target, "asset_dir": asset["asset_dir"], "center": anchor["center"],
                     "theta": anchor["theta"], "dims": new_node["D"], "swept_bbox": new_node.get("swept_bbox")}
    updated = [new_placement if entry["node_id"] == source else entry for entry in placements]
    return {**original, "nodes": nodes, "edges": edges}, updated


def _visual_review(request, evidence, original, placements, layout, updated, stage, tag, vision):
    graph_report = evidence
    if evidence.get("status") != "verified":
        probe = evidence.get("probe") or evidence.get("best_view")
        if not probe or not evidence.get("joint"):
            return {"status": "skipped", "reason": "No verified camera and joint witness for this failure."}
        graph_report = {"after": probe, "joint": evidence["joint"], "path": [0.0, evidence["q"]],
                        "target_id": request["target_id"]}
    probe_path = stage / f"probe-{tag}.png"
    try:
        capture_probe(layout, updated, graph_report, "after", probe_path)
        images = [("Observed candidate from the recorded viewer position.", probe_path)]
        if tag == "after":
            before_path = stage / "probe-before.png"
            capture_probe(original, placements, graph_report, "before", before_path)
            images.insert(0, ("Original from the same observer and camera framing.", before_path))
        return review_views(images, request["instruction"], evidence, *vision)
    except (OSError, ValueError, KeyError, RuntimeError, TimeoutError) as error:
        return {"status": "unavailable", "reason": str(error)}


def complete_asset_edit(request, original, edited, placements, stage, *, provider, model,
                        layout_retries=2, vision=None, initial_asset=None, select=layout_choice):
    """Run verification and feedback with all non-target instances held fixed."""
    errors = validate_asset_edit_request(request)
    if errors:
        raise ValueError("Invalid asset editing request: " + "; ".join(errors))
    asset = initial_asset
    attempts = []
    tried = []
    budget = layout_retries if request.get("allow_anchor_retry", True) else 0
    for index in range(budget + 1):
        anchor = request["anchor"]["center"]
        tried.append(anchor)
        _write(stage / f"attempt-{index}-request.json", request)
        if asset is None:
            asset = _generate(request, stage, index, provider, model)
        urdf = resolve_urdf(asset["asset_dir"])
        if urdf is None:
            raise ValueError("The edited asset did not produce a URDF.")
        attempt = {"anchor": anchor, "asset_dir": asset["asset_dir"]}
        attempts.append(attempt)
        try:
            report = verify(request, urdf)
        except Rejected as error:
            attempt.update(status="rejected", failure=error.evidence)
            print("[constrained edit] " + json.dumps(attempt, ensure_ascii=False), flush=True)
            if vision:
                layout, updated = _assemble(request, asset, original, edited, placements)
                attempt["vlm_feedback"] = _visual_review(request, error.evidence, original,
                                                         placements, layout, updated, stage,
                                                         f"attempt-{index}", vision)
            _write(stage / "layout_retry.json", {"status": "rejected", "attempts": attempts})
            if index == budget or error.evidence.get("kind") not in {"view", "path", "support"}:
                raise
            feedback = {**error.evidence}
            if attempt.get("vlm_feedback"):
                feedback["vlm_feedback"] = attempt["vlm_feedback"]
            request, decision, reuse = retry_anchor(
                request, urdf, tried, feedback, stage / f"layout-feedback-{index}.json",
                provider=provider, model=model, select=select,
            )
            attempt["layout_agent"] = {**decision, "next_anchor": request["anchor"]["center"],
                                       "reuse_candidate": reuse}
            _write(stage / "layout_retry.json", {"status": "retrying", "attempts": attempts})
            if not reuse:
                request["description"] += "\nPrevious geometric failure and advisory feedback: " + json.dumps(feedback)
                asset = None
        else:
            layout, updated = _assemble(request, asset, original, edited, placements, report)
            attempt["status"] = "verified"
            if vision:
                attempt["vlm_feedback"] = _visual_review(request, report, original, placements,
                                                         layout, updated, stage, "after", vision)
                _write(stage / "vlm_feedback.json", attempt["vlm_feedback"])
            for name, value in (("placement_request", request), ("asset_result", asset),
                                ("verification", report), ("layout_retry", {"status": "verified", "attempts": attempts})):
                _write(stage / f"{name}.json", value)
            print(f"[constrained edit] verified anchor {anchor} after {index} layout retries", flush=True)
            return layout, updated


def edit_asset(task, original, edited, placements, stage, *, provider, model, layout_retries=2, vision=None):
    request = plan_edit(task, original, edited, placements, provider, model)
    return complete_asset_edit(request, original, edited, placements, stage, provider=provider, model=model,
                               layout_retries=layout_retries, vision=vision)
