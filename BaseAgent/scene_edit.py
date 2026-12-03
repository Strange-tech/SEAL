"""Edit an existing LayoutAgent record and place its original URDF instances."""

import argparse
import json
import math
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory

from provider import PROVIDERS, default_provider
from runtime_env import load_runtime_environment
from subprocess_agent import (
    DEFAULT_TIMEOUT,
    LAYOUT_AGENT_DIR,
    LAYOUT_PYTHON,
    SubprocessError,
    run_layout_agent,
)


# Run record loading and geometry checks inside LayoutAgent's own environment.
_CHECK_LAYOUT = """
import json
import sys
from pathlib import Path

from sdk.validation import validate_scene_graph
from storage.repo import StorageRepo
from storage.revisions import active_room_path
from tools.compile import load_scene_graph

scene = json.loads(Path(sys.argv[1]).read_text(encoding="utf-8"))
if len(sys.argv) > 2:
    record = active_room_path(StorageRepo(Path.cwd()), sys.argv[2])
    if not record.is_file():
        raise SystemExit("The LayoutAgent edit record does not exist.")
    graph, error = load_scene_graph(record)
    if error or any(graph.get(field) != scene.get(field) for field in ("nodes", "edges")):
        raise SystemExit("The edit record does not match the supplied original layout.")
else:
    failures, _, _ = validate_scene_graph(scene)
    if failures:
        raise SystemExit("Edited layout failed validation: " + "; ".join(failures))
"""


def _check_layout(path, *record_id):
    result = subprocess.run(
        [LAYOUT_PYTHON, "-c", _CHECK_LAYOUT, str(path), *record_id],
        cwd=LAYOUT_AGENT_DIR, text=True, capture_output=True, timeout=DEFAULT_TIMEOUT,
    )
    if result.returncode:
        raise ValueError(result.stderr.strip() or "LayoutAgent scene check failed")


def _nodes_by_id(graph):
    if not isinstance(graph, dict) or not isinstance(graph.get("nodes"), list):
        raise ValueError("Expected a layout scene graph with a nodes list")
    nodes = {node["id"]: node for node in graph["nodes"]}
    if len(nodes) != len(graph["nodes"]):
        raise ValueError("Layout contains duplicate node IDs")
    return nodes


def sync_placements(original, edited, placements):
    """Transform existing URDF origins using the old and new layout poses."""
    before, after = _nodes_by_id(original), _nodes_by_id(edited)
    added = sorted(node_id for node_id in after.keys() - before.keys()
                   if after[node_id]["type"] == "object")
    if added:
        raise ValueError("New objects need assets: " + ", ".join(added))
    if not isinstance(placements, list):
        raise ValueError("Expected a list of existing URDF placements")

    result, used_ids = [], set()
    for placement in placements:
        node_id = placement["node_id"]
        if node_id not in before or node_id in used_ids or not placement.get("asset_dir"):
            raise ValueError(f"Invalid existing placement for {node_id}")
        used_ids.add(node_id)
        if node_id not in after:
            continue
        old, new = before[node_id], after[node_id]
        if any(old.get(field) != new.get(field) for field in ("D", "type", "class")):
            raise ValueError(f"{node_id} changed geometry or class and needs a new asset")
        updated = placement.copy()
        old_theta = old.get("theta", [0, 0, 0])
        new_theta = new.get("theta", [0, 0, 0])
        origin = placement["center"]
        if old_theta != new_theta:
            root_theta = placement.get("theta", old_theta)
            if any(theta[0] or theta[2] for theta in (old_theta, new_theta, root_theta)):
                raise ValueError(f"{node_id} has a non-upright rotation change")
            yaw_delta = new_theta[1] - old_theta[1]
            x, y, z = (value - center for value, center in zip(origin, old["C"]))
            c, s = math.cos(math.radians(yaw_delta)), math.sin(math.radians(yaw_delta))
            offset = (c * x + s * z, y, -s * x + c * z)
            updated["center"] = [round(value + center, 6) for value, center in zip(offset, new["C"])]
            updated["theta"] = [0, root_theta[1] + yaw_delta, 0]
        elif old["C"] != new["C"]:
            updated["center"] = [round(value + end - start, 6)
                                 for value, start, end in zip(origin, old["C"], new["C"])]
        old_swept, new_swept = old.get("swept_bbox"), new.get("swept_bbox")
        if old_swept and (not new_swept or old_swept["dims"] != new_swept["dims"]):
            raise ValueError(f"{node_id} lost or changed its measured swept dimensions")
        if old_swept != new_swept:
            updated["swept_bbox"] = new_swept
        result.append(updated)
    return result


def edit_scene(task, room_id, input_layout, input_placements, output_dir, *, provider, model,
               constrained_asset=False, layout_proposal=None, layout_retries=2, vision=None):
    """Delegate the edit and publish a new set of viewer artifacts after validation."""
    input_layout, input_placements, output_dir = (
        Path(path).expanduser().resolve() for path in (input_layout, input_placements, output_dir)
    )
    if output_dir.exists():
        raise FileExistsError(f"Output directory already exists: {output_dir}")
    original = json.loads(input_layout.read_text(encoding="utf-8"))
    placements = json.loads(input_placements.read_text(encoding="utf-8"))
    _check_layout(input_layout, room_id)
    sync_placements(original, original, placements)

    output_dir.parent.mkdir(parents=True, exist_ok=True)
    with TemporaryDirectory(prefix=".seal-edit-", dir=output_dir.parent) as temporary:
        stage = Path(temporary) / "scene"
        stage.mkdir()
        edited_path = stage / "layout.json"
        if layout_proposal is None:
            result = run_layout_agent(task, edit_room_id=room_id, emit_scene_graph=str(edited_path),
                                      provider=provider, model=model)
            if not result.get("ok"):
                raise ValueError("LayoutAgent did not produce a successful edit")
            if result.get("contract_errors"):
                raise ValueError("; ".join(result["contract_errors"]))
            proposed = result["result"]
        else:
            if not constrained_asset:
                raise ValueError("A fixed layout proposal is only supported for constrained asset edits.")
            proposed = json.loads(Path(layout_proposal).expanduser().read_text(encoding="utf-8"))
            edited_path.write_text(json.dumps(proposed, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        _check_layout(edited_path)
        if constrained_asset:
            from constrained_edit import edit_asset

            try:
                final_layout, updated = edit_asset(task, original, proposed, placements, stage,
                                                    provider=provider, model=model,
                                                    layout_retries=layout_retries, vision=vision)
            except (ValueError, OSError, SubprocessError, subprocess.TimeoutExpired):
                if (stage / "layout_retry.json").exists():
                    stage.rename(output_dir)
                    print(f"Saved unfinished edit evidence to {output_dir}")
                raise
            edited_path.write_text(json.dumps(final_layout, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
        else:
            updated = sync_placements(original, proposed, placements)
        config = {"layout": str(output_dir / "layout.json"),
                  "placements": str(output_dir / "placements.json")}
        for name, data in (("placements.json", updated), ("viewer_config.json", config)):
            (stage / name).write_text(json.dumps(data, indent=2, ensure_ascii=False) + "\n", encoding="utf-8")
        stage.rename(output_dir)
    return output_dir


def run_cli(argv):
    parser = argparse.ArgumentParser(prog="main.py edit", description=__doc__)
    parser.add_argument("--room-id", required=True, help="LayoutAgent record to edit")
    parser.add_argument("--layout", required=True, help="Original scene graph JSON")
    parser.add_argument("--placements", required=True, help="Original URDF placements JSON")
    parser.add_argument("--task", required=True, help="Natural-language edit instruction")
    parser.add_argument("--output-dir", required=True, help="New directory for the edited scene")
    parser.add_argument("--provider", choices=sorted(PROVIDERS))
    parser.add_argument("--model")
    parser.add_argument("--constrained-asset", action="store_true",
                        help="Edit one existing wall-mounted asset with verified motion and viewing goals")
    parser.add_argument("--layout-proposal", help="Reuse a saved LayoutAgent proposal for a fixed-anchor comparison")
    parser.add_argument("--layout-retries", type=int, default=2, help="Maximum same-wall anchor retries")
    parser.add_argument("--vlm-feedback", action="store_true", help="Capture actual viewpoints and request advisory VLM feedback")
    parser.add_argument("--vlm-provider", choices=sorted(PROVIDERS), default=os.environ.get("VLM_PROVIDER"))
    parser.add_argument("--vlm-model", default=os.environ.get("VLM_MODEL"))
    args = parser.parse_args(argv)
    if not 0 <= args.layout_retries <= 8:
        parser.error("--layout-retries must be in [0, 8]")
    if args.vlm_feedback and not args.constrained_asset:
        parser.error("--vlm-feedback requires --constrained-asset")
    load_runtime_environment()
    provider = (args.provider or os.environ.get("PROVIDER") or default_provider()).strip().lower()
    if provider not in PROVIDERS:
        parser.error(f"unknown provider {provider!r}")
    model = PROVIDERS[provider].resolve_model(args.model)
    vision_provider = args.vlm_provider or provider
    vision_model = args.vlm_model or (model if vision_provider == provider else None)
    try:
        target = edit_scene(args.task, args.room_id, args.layout, args.placements, args.output_dir,
                            provider=provider, model=model, constrained_asset=args.constrained_asset,
                            layout_proposal=args.layout_proposal, layout_retries=args.layout_retries,
                            vision=(vision_provider, vision_model) if args.vlm_feedback else None)
    except (OSError, ValueError, KeyError, TypeError, SubprocessError, subprocess.TimeoutExpired) as exc:
        print(f"Scene edit failed: {exc}", file=sys.stderr)
        return 1
    print(f"Edited scene and viewer config: {target}")
    return 0
