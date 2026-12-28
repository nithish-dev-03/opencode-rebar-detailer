"""End-to-end integration tests for the hardened non-destructive rebar pipeline."""
from __future__ import annotations

import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import ezdxf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".opencode" / "tools"))
sys.path.insert(0, str(ROOT / ".opencode"))

from dxf_repair_service import compute_sha256  # noqa: E402
from engineering import OutputMode  # noqa: E402
import request_pipeline  # noqa: E402


def _make_config(path: Path, build_template: bool) -> Path:
    src = (ROOT / "config.md").read_text(encoding="utf-8")
    updated = src.replace(
        "| build_template | false |",
        f"| build_template | {'true' if build_template else 'false'} |",
    )
    path.write_text(updated, encoding="utf-8")
    return path


def _make_footing_dxf(path: Path, include_col=True, duplicate_f1=False) -> Path:
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 4
    doc.layers.add("S-FNDN", color=3)
    doc.layers.add("S-FNDN-IDEN", color=2)
    doc.layers.add("S-COLS", color=4)
    msp = doc.modelspace()
    msp.add_lwpolyline([(0, 0), (1500, 0), (1500, 1500), (0, 1500)], close=True, dxfattribs={"layer": "S-FNDN"})
    msp.add_text("F1", height=250, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (750, 750)})
    if include_col:
        msp.add_lwpolyline([(550, 550), (950, 550), (950, 950), (550, 950)], close=True, dxfattribs={"layer": "S-COLS"})
    if duplicate_f1:
        msp.add_lwpolyline([(3000, 0), (4500, 0), (4500, 1500), (3000, 1500)], close=True, dxfattribs={"layer": "S-FNDN"})
        msp.add_text("F1", height=250, dxfattribs={"layer": "S-FNDN-IDEN", "insert": (3750, 750)})
    doc.saveas(str(path))
    return path


def _fake_pdf_info():
    return {
        "file": "schedule.pdf",
        "pages": 1,
        "method": "mock",
        "error": None,
        "text": "FOUNDATION SCHEDULE\nF1 1500 1500 400 T12@150 T12@150 - -\n",
    }


class TestPipelineIntegration(unittest.TestCase):
    def setUp(self):
        self._workdirs = []

    def tearDown(self):
        for wd in self._workdirs:
            shutil.rmtree(wd, ignore_errors=True)

    def _run(self, pdf, drawing, prompt, config, **kwargs):
        with mock.patch.object(request_pipeline, "extract_pdf", return_value=_fake_pdf_info()):
            res = request_pipeline.process_request(pdf, drawing, prompt, config_path=config, **kwargs)
        if res.get("work_dir"):
            self._workdirs.append(Path(res["work_dir"]))
        return res

    def test_manual_brief_mode_leaves_drawing_unchanged(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pdf = tdp / "schedule.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            dxf = _make_footing_dxf(tdp / "footing.dxf")
            cfg = _make_config(tdp / "config.md", build_template=False)
            before_hash = compute_sha256(dxf)

            res = self._run(pdf, dxf, "detail template for F1 cover 75mm", cfg)

            self.assertTrue(res["ok"])
            self.assertEqual(res["status"], "manual_brief_generated")
            self.assertFalse(res["drawing_modified"])
            self.assertEqual(compute_sha256(dxf), before_hash)
            self.assertTrue(Path(res["manual_brief_path"]).is_file())
            self.assertEqual(res["repair_status"], "VALID")
            self.assertEqual(res["geometry_match_status"], "MATCHED")
            self.assertEqual(res["rule_set_id"], "footing_reinforcement_default")
            self.assertTrue(res["requires_engineer_review"])

    def test_template_build_writes_separate_output_and_preserves_source(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pdf = tdp / "schedule.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            dxf = _make_footing_dxf(tdp / "footing.dxf")
            cfg = _make_config(tdp / "config.md", build_template=True)
            before_hash = compute_sha256(dxf)

            res = self._run(pdf, dxf, "create detail template for F1 cover 75mm", cfg)

            self.assertTrue(res["ok"], res.get("message"))
            self.assertEqual(res["status"], "template_built")
            self.assertFalse(res["drawing_modified"])
            self.assertFalse(res["original_modified"])
            self.assertEqual(compute_sha256(dxf), before_hash)
            self.assertNotEqual(Path(res["output_path"]).resolve(), dxf.resolve())
            self.assertTrue(Path(res["output_path"]).is_file())
            self.assertTrue(res["template_present_after_reload"])
            self.assertGreater(res["template_entity_count"], 0)
            self.assertEqual(res["added_handles"], [])
            self.assertEqual(res["removed_handles"], [])
            self.assertEqual(res["audit_errors"], 0)
            self.assertTrue(res["requires_engineer_review"])
            self.assertEqual(res["output_mode"], OutputMode.PRELIMINARY.value)

    def test_stops_on_ambiguous_geometry(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pdf = tdp / "schedule.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            dxf = _make_footing_dxf(tdp / "ambig.dxf", duplicate_f1=True)
            cfg = _make_config(tdp / "config.md", build_template=True)
            before_hash = compute_sha256(dxf)

            res = self._run(pdf, dxf, "create detail template for F1 cover 75mm", cfg)

            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "blocked_geometry_ambiguous")
            self.assertEqual(compute_sha256(dxf), before_hash)

    def test_stops_on_invalid_dxf(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pdf = tdp / "schedule.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            dxf = tdp / "broken.dxf"
            dxf.write_bytes(b"\x00\x01BROKEN_DXF")
            cfg = _make_config(tdp / "config.md", build_template=True)

            res = self._run(pdf, dxf, "create detail template for F1 cover 75mm", cfg)

            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "blocked_repair_invalid")
            self.assertIsNone(res["output_path"])

    def test_stops_on_detailed_mode_with_unapproved_rules(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pdf = tdp / "schedule.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            dxf = _make_footing_dxf(tdp / "footing.dxf")
            cfg = _make_config(tdp / "config.md", build_template=True)

            res = self._run(
                pdf, dxf, "create detail template for F1 cover 75mm", cfg,
                output_mode=OutputMode.DETAILED.value,
            )

            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "blocked_engineering_validation")

    def test_stops_when_cover_missing(self):
        with tempfile.TemporaryDirectory() as td:
            tdp = Path(td)
            pdf = tdp / "schedule.pdf"
            pdf.write_bytes(b"%PDF-1.4\n")
            dxf = _make_footing_dxf(tdp / "footing.dxf")
            cfg = _make_config(tdp / "config.md", build_template=True)

            res = self._run(pdf, dxf, "create detail template for F1", cfg)

            self.assertFalse(res["ok"])
            self.assertEqual(res["status"], "blocked_missing_data")
            self.assertIsNone(res["cover_mm"])


if __name__ == "__main__":
    unittest.main()
