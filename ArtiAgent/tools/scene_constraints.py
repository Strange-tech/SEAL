"""Expose room-level geometric feedback to an asset editing session."""

import json
import subprocess
import sys
from pathlib import Path

from agent.compiler import compile_urdf_report_maybe_timeout
from basic_tools import WORK_DIR


class CheckSceneConstraintsTool:
    def __init__(self, request_path):
        self.request_path = Path(request_path).resolve()

    def definition(self):
        return {
            "name": "check_scene_constraints",
            "description": (
                "Evaluate the current model.py in the fixed room context. Returns retained geometry, "
                "mounting, viewing direction, visibility and certified-motion results or a specific witness. "
                "Use after compile_model and repeat after revising the asset."
            ),
            "parameters": {"type": "object", "properties": {}},
        }

    def execute(self, args):
        verifier = Path(__file__).resolve().parents[2] / "BaseAgent" / "scene_constraints.py"
        work = Path(WORK_DIR)
        directory = work / ".scene_check"
        directory.mkdir(exist_ok=True)
        try:
            compiled = compile_urdf_report_maybe_timeout(
                work / "model.py", asset_root=directory, run_checks=False, rewrite_visual_glb=False,
            )
            candidate = directory / "model.urdf"
            candidate.write_text(compiled.urdf_xml, encoding="utf-8")
            result = subprocess.run([sys.executable, str(verifier), str(self.request_path), str(candidate)],
                                    capture_output=True, text=True, timeout=120)
            if result.returncode:
                return json.dumps({"status": "unverified", "reason": result.stderr[-1800:]})
            report = json.loads(result.stdout)
            if report.get("status") == "verified":
                report.pop("path")
            return json.dumps(report, ensure_ascii=False)
        except (ValueError, OSError, subprocess.TimeoutExpired) as error:
            return json.dumps({"status": "unverified", "reason": str(error)})
