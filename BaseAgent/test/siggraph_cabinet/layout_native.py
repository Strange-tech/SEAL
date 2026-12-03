"""Run the existing LayoutAgent compiler on static and swept scene graphs."""

import copy
import json
from pathlib import Path
import sys
import tempfile
import time

sys.path.insert(0, str(Path(__file__).resolve().parents[3] / "LayoutAgent"))

from main import apply_bboxes_to_graph
from tools.compile import compile_layout


def main():
    inputs = json.load(sys.stdin)
    output = {}
    with tempfile.TemporaryDirectory(prefix="seal-layout-baseline-") as tmp:
        room = Path(tmp) / "room.py"
        for case_id, scene, bboxes in inputs:
            checks = {}
            for name in ("static", "swept"):
                graph = copy.deepcopy(scene)
                start = time.perf_counter()
                if name == "swept":
                    apply_bboxes_to_graph(graph, bboxes)
                room.write_text("scene = " + repr(graph), encoding="utf-8")
                _, failures, warnings, notes, _, _ = compile_layout(room)
                checks[name] = {
                    "accepted": not failures, "failures": failures,
                    "warnings": warnings, "notes": notes,
                    "elapsed_ms": (time.perf_counter() - start) * 1000,
                }
            output[case_id] = checks
    print(json.dumps(output))


if __name__ == "__main__":
    main()
