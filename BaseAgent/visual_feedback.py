"""Render room probes and request advisory feedback from an image model."""

import json
import tempfile
from pathlib import Path

from probe_render import render_probe
from provider import Provider, image_path_to_data_url
from room_viewer import build_scene


def capture_probe(graph, placements, report, mode, output):
    with tempfile.TemporaryDirectory(prefix="seal-probe-") as temp:
        layout = Path(temp) / "layout.json"
        layout.write_text(json.dumps(graph), encoding="utf-8")
        scene, mesh_map = build_scene(layout, [], placements)
    if scene.get("error") or not scene.get("urdfs"):
        raise ValueError(scene.get("error") or "No mesh asset available for view rendering.")
    render_probe(scene, mesh_map, report, mode, output)


def review_views(images, task, evidence, provider_name, model):
    provider = Provider(provider_name, model=model)
    if not provider.spec.supports_image_content:
        raise ValueError(f"Provider {provider_name} is not configured to send images.")
    # Reasoning models count internal tokens toward the completion budget.
    provider.max_tokens = 4096
    content = [{"type": "text", "text": (
        "Inspect the attached room renders from the specified observer. "
        "Describe facing, visible occlusion, and the preservation of surrounding furniture when visible. "
        "If an obstacle is present, identify the visible evidence and suggest a change to the mount or anchor. "
        "Keep feedback brief and avoid claiming visibility of hidden regions or certifying motion from a still image. "
        "The geometry report is authoritative for acceptance. This is advisory feedback for the agents."
        "\nUser task: " + task + "\nGeometry evidence: " + json.dumps(evidence, ensure_ascii=False)
    )}]
    for label, image in images:
        content.append({"type": "text", "text": label})
        content.append({"type": "image_url", "image_url": {"url": image_path_to_data_url(image)}})
    response = provider.send([{"role": "user", "content": content}])
    choice = response["choices"][0]
    description = choice["message"].get("content")
    if not description:
        reason = choice.get("finish_reason", "unknown")
        raise ValueError(f"The image model returned no visual feedback (finish_reason={reason}).")
    return {"status": "reviewed", "provider": provider.name, "model": provider.model,
            "observation": description[:3000], "images": [path.name for _, path in images]}
