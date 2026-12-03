"""Run the production retry loop against the saved, calibrated television fixture."""

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from anchor_retry import moved_request
from constrained_edit import complete_asset_edit


def read(path):
    return json.loads(path.read_text(encoding="utf-8"))


def fixture(base):
    snapshot = base / "output/edits/tv-wall-mount-20261202T155652032634587Z"
    prefix = base / "output/layoutagent/create-a-living-and-dining-room-for-the-initial-"
    request = read(snapshot / "placement_request.json")
    request = moved_request(request, [-.8, *request["anchor"]["center"][1:]])
    return (request, read(prefix.with_name(prefix.name + "_refined.json")),
            read(snapshot / "layout.json"), read(prefix.with_name(prefix.name + "_placements.json")),
            read(snapshot / "asset_result.json"))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("output", type=Path)
    parser.add_argument("--provider", default="deepseek")
    parser.add_argument("--model", default="deepseek-flash")
    parser.add_argument("--vlm-feedback", action="store_true")
    args = parser.parse_args()
    base = Path(__file__).resolve().parents[1]
    request, original, edited, placements, asset = fixture(base)
    args.output.mkdir(parents=True)
    layout, placements = complete_asset_edit(
        request, original, edited, placements, args.output,
        provider=args.provider, model=args.model, initial_asset=asset,
        vision=(args.provider, args.model) if args.vlm_feedback else None,
    )
    for name, value in (("layout", layout), ("placements", placements)):
        (args.output / f"{name}.json").write_text(json.dumps(value, ensure_ascii=False, indent=2) + "\n")
    report = read(args.output / "layout_retry.json")
    assert [entry["status"] for entry in report["attempts"]] == ["rejected", "verified"]
    assert report["attempts"][0]["layout_agent"]["reuse_candidate"]
    if args.vlm_feedback:
        assert report["attempts"][0]["vlm_feedback"]["status"] == "reviewed", report
        assert read(args.output / "vlm_feedback.json")["status"] == "reviewed", report
    print(f"Verified replay artifacts: {args.output.resolve()}")


if __name__ == "__main__":
    main()
