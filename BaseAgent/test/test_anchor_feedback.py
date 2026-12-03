"""Offline geometry and retry regressions against the archived articulated asset."""

import copy
import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch
from xml.etree import ElementTree

import fcl
import numpy as np

from replay_anchor_feedback import fixture, read
from constrained_edit import complete_asset_edit
from room_viewer import resolve_urdf
from scene_constraints import Box, Rejected, Robot, scene_pose, verify


class AnchorFeedbackTests(unittest.TestCase):
    def setUp(self):
        base = Path(__file__).resolve().parents[1]
        request, self.original, self.edited, self.placements, self.asset = fixture(base)
        self.bad = request
        self.good = copy.deepcopy(request)
        self.good["anchor"]["center"][0] = -1.2
        self.urdf = resolve_urdf(self.asset["asset_dir"])

    def edited_urdf(self, directory, *, upper=None, reach=None):
        tree = ElementTree.parse(self.urdf)
        root = tree.getroot()
        joint = next(j for j in root.findall("joint") if j.attrib["type"] == "revolute")
        for mesh in root.findall(".//mesh"):
            mesh.attrib["filename"] = str((self.urdf.parent / mesh.attrib["filename"]).resolve())
        if upper is not None:
            joint.find("limit").attrib["upper"] = str(upper)
        if reach is not None:
            origin = joint.find("origin")
            xyz = origin.attrib["xyz"].split()
            xyz[2] = str(reach)
            origin.attrib["xyz"] = " ".join(xyz)
        path = Path(directory) / "fixture.urdf"
        tree.write(path)
        return path

    def test_joint_range_limit_is_reported(self):
        with tempfile.TemporaryDirectory() as directory:
            limited = self.edited_urdf(directory, upper=.30)
            with self.assertRaises(Rejected) as caught:
                verify(self.good, limited)
        evidence = caught.exception.evidence
        self.assertEqual(evidence["kind"], "view")
        self.assertGreater(evidence["best_view"]["angle_deg"], self.good["view_tolerance_deg"])
        self.assertEqual(evidence["best_view"]["occluders"], [])

    def test_short_reach_has_wall_occlusion(self):
        with tempfile.TemporaryDirectory() as directory:
            short = self.edited_urdf(directory, reach=.22)
            with self.assertRaises(Rejected) as caught:
                verify(self.good, short)
        evidence = caught.exception.evidence
        self.assertEqual(evidence["kind"], "view")
        self.assertIn(self.good["support_id"], evidence["best_view"]["occluders"])
        self.assertLess(evidence["best_view"]["angle_deg"], self.good["view_tolerance_deg"])

    def test_clear_endpoints_do_not_hide_intermediate_collision(self):
        request = copy.deepcopy(self.good)
        request["view_tolerance_deg"] = 9.0
        node = {"id": "regression_obstruction", "type": "object",
                "C": [-1.656, 1.205, .602], "D": [.025, .025, .025], "theta": [0, 0, 0]}
        obstacle = Box(node["id"], np.array(node["C"]), np.array(node["D"]), np.eye(3)).collision_object()
        robot = Robot(self.urdf)
        root = scene_pose(request["anchor"]["center"], request["anchor"]["theta"])
        clear = verify(request, self.urdf)
        for q in (0.0, clear["path"][-1]):
            for boxes in robot.world_shapes(robot.frames(q, root)).values():
                for box in boxes:
                    gap = fcl.distance(box.collision_object(), obstacle, fcl.DistanceRequest(), fcl.DistanceResult())
                    self.assertGreater(gap, 0)
        request["obstacles"].append(node)
        with self.assertRaises(Rejected) as caught:
            verify(request, self.urdf)
        evidence = caught.exception.evidence
        self.assertEqual(evidence["kind"], "path")
        self.assertEqual(evidence["witness"]["other"], node["id"])
        self.assertGreater(evidence["q"], 0.0)
        self.assertLess(evidence["q"], clear["path"][-1])

    def test_layout_gets_the_actual_witness_and_only_changes_the_anchor(self):
        observation = {"status": "reviewed", "observation": "An advisory image observation"}

        def select(path, _provider, _model):
            request = read(path)
            failure = request["failure"]
            self.assertIn("tall_cabinet", failure["best_view"]["occluders"])
            self.assertEqual(failure["vlm_feedback"], observation)
            self.assertEqual(request["view_references"], self.bad["views"])
            self.assertTrue(request["candidates"][0]["verified"])
            return {"candidate_id": request["candidates"][0]["id"], "reason": "choose closest verified anchor"}

        with tempfile.TemporaryDirectory() as directory, patch("constrained_edit._visual_review", return_value=observation):
            stage = Path(directory)
            layout, placements = complete_asset_edit(
                self.bad, self.original, self.edited, self.placements, stage,
                provider="offline", model="offline", select=select, initial_asset=self.asset,
                vision=("offline", "offline"),
            )
            attempts = read(stage / "layout_retry.json")["attempts"]
            self.assertEqual([step["status"] for step in attempts], ["rejected", "verified"])
            self.assertTrue(attempts[0]["layout_agent"]["reuse_candidate"])
            self.assertAlmostEqual(attempts[1]["anchor"][0], -.85)
            self.assertEqual(read(stage / "placement_request.json")["views"], self.bad["views"])
        old_nodes = {n["id"]: n for n in self.original["nodes"] if n["id"] != self.bad["source_id"]}
        new_nodes = {n["id"]: n for n in layout["nodes"] if n["id"] != self.bad["target_id"]}
        self.assertEqual(old_nodes, new_nodes)
        slot = next(p for p in placements if p["node_id"] == self.bad["target_id"])
        self.assertEqual(slot["asset_dir"], self.asset["asset_dir"])

    def test_locked_mount_does_not_call_layout_agent(self):
        request = {**self.bad, "allow_anchor_retry": False}
        with tempfile.TemporaryDirectory() as directory, self.assertRaises(Rejected):
            complete_asset_edit(
                request, self.original, self.edited, self.placements, Path(directory),
                provider="offline", model="offline", initial_asset=self.asset,
                select=lambda *_: self.fail("A locked anchor was offered to LayoutAgent."),
            )


if __name__ == "__main__":
    unittest.main()
