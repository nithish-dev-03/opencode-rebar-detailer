"""Unit tests for the non-destructive DXF repair and preservation audit service."""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

import ezdxf

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / ".opencode" / "tools"))

from dxf_repair_service import RepairStatus, compute_sha256, repair_dxf  # noqa: E402
from repair_structural_dxf import repair as legacy_repair  # noqa: E402


def _make_rich_dxf(path: Path) -> Path:
    doc = ezdxf.new("R2018", setup=True)
    doc.header["$INSUNITS"] = 4  # mm
    doc.layers.add("S-FNDN", color=3, linetype="CONTINUOUS")
    locked = doc.layers.add("LOCKED_REF", color=1, linetype="CONTINUOUS")
    locked.lock()
    hidden = doc.layers.add("OFF_LAYER", color=5, linetype="CONTINUOUS")
    hidden.off()
    doc.appids.add("MY_APP")
    doc.styles.add("CUSTOM_TXT", font="txt")

    # Nested blocks
    inner = doc.blocks.new("INNER_SYM")
    inner.add_circle((0, 0), 50, dxfattribs={"layer": "0"})
    outer = doc.blocks.new("OUTER_SYM")
    outer.add_line((0, 0), (100, 0), dxfattribs={"layer": "0"})
    outer.add_blockref("INNER_SYM", (50, 0))

    msp = doc.modelspace()
    poly = msp.add_lwpolyline([(0, 0), (1500, 0), (1500, 1500), (0, 1500)], close=True, dxfattribs={"layer": "S-FNDN"})
    poly.set_xdata("MY_APP", [(1000, "FOOTING_META")])
    msp.add_text("F1", height=200, dxfattribs={"layer": "S-FNDN", "insert": (750, 750), "style": "CUSTOM_TXT"})
    msp.add_blockref("OUTER_SYM", (2000, 0), dxfattribs={"layer": "S-FNDN"})

    # Multiple paperspace layouts
    ps1 = doc.layouts.get("Layout1")
    ps1.add_text("SHEET 1", height=10, dxfattribs={"insert": (10, 10)})
    ps2 = doc.layouts.new("Layout2")
    ps2.add_line((0, 0), (100, 100))

    doc.saveas(str(path))
    return path


class TestDxfRepairService(unittest.TestCase):
    def test_valid_rich_dxf_preserved_unchanged(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_rich_dxf(Path(td) / "valid.dxf")
            before_hash = compute_sha256(src)
            job = Path(td) / "job"

            rep = repair_dxf(src, job_dir=job)

            self.assertEqual(rep.status, RepairStatus.VALID.value)
            self.assertFalse(rep.original_modified)
            self.assertEqual(rep.original_sha256, before_hash)
            self.assertEqual(compute_sha256(src), before_hash)
            self.assertTrue((job / "input" / "original.dxf").is_file())
            self.assertTrue((job / "reports" / "repair_report.json").is_file())
            self.assertTrue(rep.preservation.layers_preserved)
            self.assertTrue(rep.preservation.blocks_preserved)
            self.assertTrue(rep.preservation.layouts_preserved)
            self.assertTrue(rep.preservation.styles_preserved)
            self.assertTrue(rep.preservation.appids_preserved)
            self.assertTrue(rep.preservation.xdata_preserved)
            self.assertTrue(rep.preservation.modelspace_verified)
            self.assertEqual(rep.missing_entities, [])
            self.assertEqual(rep.modified_entities, [])

    def test_refuses_overwrite_source(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_rich_dxf(Path(td) / "src.dxf")
            with self.assertRaises(ValueError):
                repair_dxf(src, output_dxf=src)

    def test_invalid_non_dxf_file(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "junk.bin"
            src.write_bytes(b"\x00\x01\x02NOT_A_DXF")
            before_hash = compute_sha256(src)

            rep = repair_dxf(src, job_dir=Path(td) / "job")

            self.assertEqual(rep.status, RepairStatus.INVALID.value)
            self.assertFalse(rep.is_safe_for_pipeline)
            self.assertEqual(compute_sha256(src), before_hash)

    def test_missing_subclass_markers_recoverable_without_modifying_original(self):
        # Corrupted R2018 DXF (duplicate handle + missing subclass marker + truncated trailer)
        raw = "\n".join([
            "0", "SECTION", "2", "HEADER",
            "9", "$ACADVER", "1", "AC1032",
            "9", "$INSUNITS", "70", "4",
            "0", "ENDSEC",
            "0", "SECTION", "2", "ENTITIES",
            "0", "LINE", "5", "BAD!", "8", "S-FNDN", "10", "0", "20", "0", "11", "1500", "21", "0",
            "0", "LINE", "5", "100", "8", "S-FNDN", "10", "1500", "20", "0", "11", "1500", "21", "1500",
            "0", "LINE", "5", "100", "8", "S-FNDN", "10", "1500", "20", "1500", "11", "0", "21", "1500",
            "0", "LINE", "5", "102", "8", "S-FNDN", "10", "0", "20", "1500", "11", "0", "21", "0",
            "0", "TEXT", "5", "103", "8", "S-FNDN", "10", "750", "20", "750", "40", "200", "1", "F1",
            "0", "ENDSEC",
            "0", "EOF",
        ])
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "minimal.dxf"
            src.write_text(raw, encoding="utf-8")
            before_hash = compute_sha256(src)
            job = Path(td) / "job"

            rep = repair_dxf(src, job_dir=job)

            self.assertIn(
                rep.status,
                {RepairStatus.RECOVERABLE.value, RepairStatus.REPAIRED.value, RepairStatus.PARTIALLY_RECOVERED.value},
            )
            self.assertFalse(rep.original_modified)
            self.assertEqual(compute_sha256(src), before_hash)
            self.assertIsNotNone(rep.repaired_path)
            doc = ezdxf.readfile(rep.repaired_path)
            # Duplicate handle #100 may be deduplicated by ezdxf.recover, so verify it was flagged if dropped.
            self.assertGreaterEqual(len(list(doc.modelspace())), 4)
            if len(list(doc.modelspace())) < 5:
                self.assertEqual(rep.status, RepairStatus.PARTIALLY_RECOVERED.value)
            self.assertTrue(rep.requires_engineer_review)

    def test_unsupported_proxy_entity_flagged(self):
        raw = "\n".join([
            "0", "SECTION", "2", "HEADER",
            "9", "$ACADVER", "1", "AC1032",
            "9", "$INSUNITS", "70", "4",
            "0", "ENDSEC",
            "0", "SECTION", "2", "ENTITIES",
            "0", "LINE", "5", "10", "8", "0", "10", "0", "20", "0", "11", "100", "21", "0",
            "0", "ACAD_PROXY_ENTITY", "5", "99", "8", "0",
            "0", "ENDSEC",
            "0", "EOF",
        ])
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "proxy.dxf"
            src.write_text(raw, encoding="utf-8")
            rep = repair_dxf(src, job_dir=Path(td) / "job")
            self.assertTrue(
                len(rep.unsupported_entities) > 0 or len(rep.missing_entities) > 0,
                f"Expected proxy entity to be reported, got {rep.to_dict()}",
            )
            self.assertTrue(rep.requires_engineer_review)
            self.assertTrue(any("proxy" in w.lower() or "unsupported" in w.lower() for w in rep.warnings))

    def test_recovery_failure_on_corrupted_section(self):
        with tempfile.TemporaryDirectory() as td:
            src = Path(td) / "corrupt.dxf"
            src.write_text("0\nSECTION\n2\nBROKEN\nGARBAGE\n!@#$", encoding="utf-8")
            before_hash = compute_sha256(src)

            rep = repair_dxf(src, job_dir=Path(td) / "job")

            self.assertIn(rep.status, {RepairStatus.INVALID.value, RepairStatus.RECOVERY_FAILED.value, RepairStatus.PARTIALLY_RECOVERED.value})
            self.assertEqual(compute_sha256(src), before_hash)
            self.assertFalse(rep.is_safe_for_pipeline)

    def test_legacy_repair_wrapper_is_non_destructive(self):
        with tempfile.TemporaryDirectory() as td:
            src = _make_rich_dxf(Path(td) / "in.dxf")
            out = Path(td) / "out.dxf"
            before_hash = compute_sha256(src)

            data = legacy_repair(src, out, Path(td) / "rep.json")

            self.assertEqual(data["status"], RepairStatus.VALID.value)
            self.assertTrue(data["repaired"])
            self.assertTrue(out.is_file())
            self.assertEqual(compute_sha256(src), before_hash)
            self.assertTrue((Path(td) / "rep.json").is_file())


if __name__ == "__main__":
    unittest.main()
