"""Unit tests for the explainable, ambiguity-aware geometry matching service."""
from __future__ import annotations

import math
import sys
import unittest
from pathlib import Path

import ezdxf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".opencode" / "tools"))

from geometry_matching_service import (  # noqa: E402
    DimensionValidationStatus,
    MatchStatus,
    MatchingConfig,
    match_column_geometry,
    match_footing_geometry,
)


def _rotate_pts(pts, angle_deg, cx=0.0, cy=0.0):
    rad = math.radians(angle_deg)
    c, s = math.cos(rad), math.sin(rad)
    return [(cx + (x - cx) * c - (y - cy) * s, cy + (x - cx) * s + (y - cy) * c) for x, y in pts]


class TestGeometryMatchingService(unittest.TestCase):
    def _new_doc(self):
        doc = ezdxf.new("R2018")
        doc.layers.add("S-FNDN")
        doc.layers.add("S-FNDN-IDEN")
        doc.layers.add("S-COLS")
        return doc

    def test_single_footing_matches(self):
        doc = self._new_doc()
        msp = doc.modelspace()
        poly = msp.add_lwpolyline([(0, 0), (1500, 0), (1500, 1500), (0, 1500)], close=True, dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F1", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (750, 750)})

        res = match_footing_geometry(msp, "F1", expected_dims_mm=(1500, 1500))
        self.assertEqual(res.status, MatchStatus.MATCHED.value)
        self.assertEqual(res.selected_entity_handle, poly.dxf.handle)
        self.assertEqual(res.dimension_validation, DimensionValidationStatus.PASSED.value)
        self.assertGreaterEqual(res.confidence, 0.85)
        self.assertEqual(res.detected_dimensions_mm, {"width": 1500.0, "length": 1500.0})

    def test_multiple_nearby_footings_selects_correct_label(self):
        doc = self._new_doc()
        msp = doc.modelspace()
        p1 = msp.add_lwpolyline([(0, 0), (1500, 0), (1500, 1500), (0, 1500)], close=True, dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F1", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (750, 750)})
        msp.add_lwpolyline([(2000, 0), (3500, 0), (3500, 1500), (2000, 1500)], close=True, dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F2", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (2750, 750)})

        res = match_footing_geometry(msp, "F1", expected_dims_mm=(1500, 1500))
        self.assertEqual(res.status, MatchStatus.MATCHED.value)
        self.assertEqual(res.selected_entity_handle, p1.dxf.handle)

    def test_ambiguous_duplicate_candidates_triggers_clarification(self):
        doc = self._new_doc()
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (1500, 0), (1500, 1500), (0, 1500)], close=True, dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F1", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (750, 750)})
        msp.add_lwpolyline([(3000, 0), (4500, 0), (4500, 1500), (3000, 1500)], close=True, dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F1", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (3750, 750)})

        res = match_footing_geometry(msp, "F1", expected_dims_mm=(1500, 1500))
        self.assertEqual(res.status, MatchStatus.AMBIGUOUS.value)
        self.assertTrue(res.requires_user_selection)
        self.assertEqual(res.candidate_count, 2)

    def test_missing_label_returns_no_match(self):
        doc = self._new_doc()
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (1500, 0), (1500, 1500), (0, 1500)], close=True, dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F9", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (750, 750)})

        res = match_footing_geometry(msp, "F1", expected_dims_mm=(1500, 1500))
        self.assertEqual(res.status, MatchStatus.NO_MATCH.value)

    def test_rotated_footing_true_dimensions_extracted(self):
        doc = self._new_doc()
        msp = doc.modelspace()
        pts = _rotate_pts([(0, 0), (1800, 0), (1800, 1200), (0, 1200)], 30.0, cx=900, cy=600)
        msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F1", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (900, 600)})

        res = match_footing_geometry(msp, "F1", expected_dims_mm=(1800, 1200))
        self.assertEqual(res.status, MatchStatus.MATCHED.value)
        self.assertAlmostEqual(res.rotation_degrees, 30.0, delta=0.5)
        self.assertAlmostEqual(res.detected_dimensions_mm["width"], 1800.0, delta=1.0)
        self.assertAlmostEqual(res.detected_dimensions_mm["length"], 1200.0, delta=1.0)
        self.assertEqual(res.dimension_validation, DimensionValidationStatus.PASSED.value)

    def test_rotated_footing_rejected_when_disallowed(self):
        doc = self._new_doc()
        msp = doc.modelspace()
        pts = _rotate_pts([(0, 0), (1800, 0), (1800, 1200), (0, 1200)], 25.0, cx=900, cy=600)
        msp.add_lwpolyline(pts, close=True, dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F1", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (900, 600)})

        cfg = MatchingConfig(allow_rotated=False)
        res = match_footing_geometry(msp, "F1", expected_dims_mm=(1800, 1200), config=cfg)
        self.assertEqual(res.status, MatchStatus.NO_MATCH.value)
        self.assertTrue(any("allow_rotated" in r.get("reason", "") for r in res.rejected_candidates))

    def test_open_polyline_rejected(self):
        doc = self._new_doc()
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (1500, 0), (1500, 1500), (0, 1500)], close=False, dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F1", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (750, 750)})

        res = match_footing_geometry(msp, "F1", expected_dims_mm=(1500, 1500))
        self.assertEqual(res.status, MatchStatus.NO_MATCH.value)
        self.assertTrue(any("Open polyline" in r.get("reason", "") for r in res.rejected_candidates))

    def test_polyline_entity_and_nested_block_insert(self):
        doc = self._new_doc()
        # 2D POLYLINE footing
        msp = doc.modelspace()
        msp.add_polyline2d([(0, 0), (1500, 0), (1500, 1500), (0, 1500)], close=True, dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F1", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (750, 750)})
        res1 = match_footing_geometry(msp, "F1", expected_dims_mm=(1500, 1500))
        self.assertEqual(res1.status, MatchStatus.MATCHED.value)
        self.assertEqual(res1.geometry_type, "POLYLINE")

        # Nested INSERT block transformation
        doc2 = self._new_doc()
        inner = doc2.blocks.new("FTG_INNER")
        inner.add_lwpolyline([(-750, -750), (750, -750), (750, 750), (-750, 750)], close=True, dxfattribs={"layer": "0"})
        outer = doc2.blocks.new("FTG_OUTER")
        outer.add_blockref("FTG_INNER", (0, 0))
        msp2 = doc2.modelspace()
        ins = msp2.add_blockref("FTG_OUTER", (5000, 5000), dxfattribs={"layer": "S-FNDN", "rotation": 45.0})
        msp2.add_text("F3", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (5000, 5000)})

        res2 = match_footing_geometry(msp2, "F3", expected_dims_mm=(1500, 1500))
        self.assertEqual(res2.status, MatchStatus.MATCHED.value)
        self.assertEqual(res2.selected_entity_handle, ins.dxf.handle)
        self.assertAlmostEqual(res2.rotation_degrees, 45.0, delta=0.5)
        self.assertAlmostEqual(res2.detected_dimensions_mm["width"], 1500.0, delta=1.0)

    def test_dimension_mismatch_rejected(self):
        doc = self._new_doc()
        msp = doc.modelspace()
        msp.add_lwpolyline([(0, 0), (2400, 0), (2400, 1500), (0, 1500)], close=True, dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F1", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (1200, 750)})

        res = match_footing_geometry(msp, "F1", expected_dims_mm=(1500, 1500))
        self.assertEqual(res.status, MatchStatus.DIMENSION_MISMATCH.value)
        self.assertEqual(res.dimension_validation, DimensionValidationStatus.MISMATCH.value)
        self.assertTrue(res.requires_user_selection)

    def test_line_loop_rotated_and_column_matching(self):
        doc = self._new_doc()
        msp = doc.modelspace()
        f_pts = _rotate_pts([(0, 0), (1600, 0), (1600, 1600), (0, 1600)], 20.0, cx=800, cy=800)
        for i in range(4):
            msp.add_line(f_pts[i], f_pts[(i + 1) % 4], dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F1", height=200, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (800, 800)})
        c_pts = _rotate_pts([(600, 600), (1000, 600), (1000, 1000), (600, 1000)], 20.0, cx=800, cy=800)
        msp.add_lwpolyline(c_pts, close=True, dxfattribs={"layer": "S-COLS"})

        fres = match_footing_geometry(msp, "F1", expected_dims_mm=(1600, 1600))
        self.assertEqual(fres.status, MatchStatus.MATCHED.value)
        self.assertEqual(fres.geometry_type, "LINE_LOOP")
        cres = match_column_geometry(msp, fres.rect, footing_corners=fres.corners)
        self.assertEqual(cres.status, MatchStatus.MATCHED.value)
        self.assertAlmostEqual(cres.rotation_degrees, 20.0, delta=0.5)

    def test_ambiguous_dual_column_detected(self):
        doc = self._new_doc()
        msp = doc.modelspace()
        msp.add_lwpolyline([(200, 500), (500, 500), (500, 900), (200, 900)], close=True, dxfattribs={"layer": "S-COLS"})
        msp.add_lwpolyline([(1100, 500), (1400, 500), (1400, 900), (1100, 900)], close=True, dxfattribs={"layer": "S-COLS"})

        cres = match_column_geometry(msp, [0, 0, 1600, 1600])
        self.assertEqual(cres.status, MatchStatus.AMBIGUOUS.value)
        self.assertTrue(cres.requires_user_selection)


if __name__ == "__main__":
    unittest.main()
