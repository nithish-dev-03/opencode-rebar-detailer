"""Unit tests for PDF/DWG/DXF preflight, path resolution, and ODA discovery."""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = PROJECT_ROOT / ".opencode" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import convert_dwg  # noqa: E402
import input_preflight  # noqa: E402
import resolve_request  # noqa: E402
from errors import (  # noqa: E402
    CONVERSION_FAILED,
    CONVERTER_NOT_FOUND,
    INPUT_FILE_NOT_FOUND,
    INVALID_DWG_DXF,
    INVALID_PDF,
    PipelineError,
)


def _write_pdf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\n%%EOF\n")
    return path


def _write_dxf(path: Path) -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text("0\nSECTION\n2\nHEADER\n0\nENDSEC\n0\nEOF\n", encoding="utf-8")
    return path


def _write_dwg(path: Path, header: bytes = b"AC1032") -> Path:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(header + b"\x00" * 64)
    return path


class TestInputPreflight(unittest.TestCase):
    def test_valid_pdf_with_spaces(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf = _write_pdf(Path(tmp) / "folder with spaces" / "Foundation Schedule.pdf")
            res = input_preflight.validate_pdf(pdf)
            self.assertTrue(res["ok"])
            self.assertIsNone(res["error_code"])

    def test_missing_pdf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            res = input_preflight.validate_pdf(Path(tmp) / "missing.pdf")
            self.assertFalse(res["ok"])
            self.assertEqual(res["error_code"], INPUT_FILE_NOT_FOUND)

    def test_invalid_pdf_bad_header(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "not_a_pdf.pdf"
            bad.write_text("hello world", encoding="utf-8")
            res = input_preflight.validate_pdf(bad)
            self.assertFalse(res["ok"])
            self.assertEqual(res["error_code"], INVALID_PDF)

    def test_relative_pdf_resolved_against_base_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp) / "project dir"
            _write_pdf(base / "inputs" / "schedule.pdf")
            res = input_preflight.validate_pdf("inputs/schedule.pdf", base_dir=base)
            self.assertTrue(res["ok"])

    def test_valid_ascii_and_binary_dxf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dxf = _write_dxf(Path(tmp) / "plan.dxf")
            res = input_preflight.validate_drawing(dxf)
            self.assertTrue(res["ok"])
            self.assertEqual(res["detected_format"], "dxf_ascii")
            self.assertFalse(res["is_dwg"])

            bdxf = Path(tmp) / "binary.dxf"
            bdxf.write_bytes(b"AutoCAD Binary DXF\r\n\x1a\x00\x00")
            res_b = input_preflight.validate_drawing(bdxf)
            self.assertTrue(res_b["ok"])
            self.assertEqual(res_b["detected_format"], "dxf_binary")

    def test_native_dwg_disguised_as_dxf_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            fake_dxf = _write_dwg(Path(tmp) / "actually_dwg.dxf", b"AC1032")
            res = input_preflight.validate_drawing(fake_dxf)
            self.assertFalse(res["ok"])
            self.assertEqual(res["error_code"], INVALID_DWG_DXF)
            self.assertEqual(res["detected_format"], "dwg")

    def test_invalid_file_named_dwg_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_dwg = _write_dxf(Path(tmp) / "actually_dxf.dwg")
            res = input_preflight.validate_drawing(bad_dwg)
            self.assertFalse(res["ok"])
            self.assertEqual(res["error_code"], INVALID_DWG_DXF)

    def test_valid_dwg_missing_converter_windows_and_linux(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dwg = _write_dwg(Path(tmp) / "footing.dwg", b"AC1032")
            with mock.patch.object(convert_dwg, "find_oda", return_value=None):
                res_win = input_preflight.validate_drawing(dwg, is_win=True)
                self.assertFalse(res_win["ok"])
                self.assertEqual(res_win["error_code"], CONVERTER_NOT_FOUND)
                self.assertFalse(res_win["converter"]["xvfb_required"])

                res_lin = input_preflight.validate_drawing(dwg, is_win=False)
                self.assertFalse(res_lin["ok"])
                self.assertEqual(res_lin["error_code"], CONVERTER_NOT_FOUND)
                self.assertTrue(res_lin["converter"]["xvfb_required"])

    def test_linux_missing_xvfb_detected(self) -> None:
        with mock.patch.object(convert_dwg, "find_oda", return_value="/opt/oda/ODAFileConverter"), \
             mock.patch.object(convert_dwg, "find_xvfb", return_value=None):
            status = convert_dwg.check_converter_readiness(is_win=False)
            self.assertFalse(status["ok"])
            self.assertEqual(status["error_code"], CONVERTER_NOT_FOUND)
            self.assertTrue(status["xvfb_required"])

    def test_windows_oda_ready_without_xvfb(self) -> None:
        with mock.patch.object(convert_dwg, "find_oda", return_value=r"C:\ODA\ODAFileConverter.exe"):
            status = convert_dwg.check_converter_readiness(is_win=True)
            self.assertTrue(status["ok"])
            self.assertFalse(status["xvfb_required"])
            self.assertIsNone(status["xvfb"])

    def test_windows_oda_program_files_discovery(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pf = Path(tmp) / "Program Files"
            exe = pf / "ODA" / "ODAFileConverter 25.12.0" / "ODAFileConverter.exe"
            exe.parent.mkdir(parents=True, exist_ok=True)
            exe.write_bytes(b"MZ")
            with mock.patch("convert_dwg.shutil.which", return_value=None):
                found = convert_dwg.find_oda(env={"PROGRAMFILES": str(pf)}, is_win=True)
            self.assertEqual(found, str(exe))

    def test_conversion_failure_raises_structured_error(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dwg = _write_dwg(Path(tmp) / "in.dwg")
            out_dxf = Path(tmp) / "out.dxf"
            fake_ready = {
                "ok": True,
                "error_code": None,
                "platform": "windows",
                "oda_file_converter": "C:\\ODA\\ODAFileConverter.exe",
                "xvfb": None,
                "xvfb_required": False,
                "message": "ready",
                "hint": None,
            }
            fake_proc = {"ok": False, "returncode": 2, "stdout": "", "stderr": "boom", "timed_out": False, "error": None}
            with mock.patch.object(convert_dwg, "check_converter_readiness", return_value=fake_ready), \
                 mock.patch.object(convert_dwg, "run_command", return_value=fake_proc):
                with self.assertRaises(PipelineError) as ctx:
                    convert_dwg._convert(dwg, out_dxf, "DXF", "ACAD2018", is_win=True)
                self.assertEqual(ctx.exception.code, CONVERSION_FAILED)

    def test_windows_conversion_skips_xvfb_and_validates_output(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dwg = _write_dwg(Path(tmp) / "FOOTING WITH SPACE.DWG")
            out_dxf = Path(tmp) / "out.dxf"
            fake_ready = {
                "ok": True,
                "error_code": None,
                "platform": "windows",
                "oda_file_converter": r"C:\ODA\ODAFileConverter.exe",
                "xvfb": None,
                "xvfb_required": False,
                "message": "ready",
                "hint": None,
            }

            def fake_run(cmd, **kwargs):
                out_dir = Path(cmd[2])
                (out_dir / "source.dxf").write_text("0\nSECTION\n2\nHEADER\n0\nENDSEC\n0\nEOF\n", encoding="utf-8")
                return {"ok": True, "returncode": 0, "stdout": "", "stderr": "", "timed_out": False, "error": None}

            with mock.patch.object(convert_dwg, "check_converter_readiness", return_value=fake_ready), \
                 mock.patch.object(convert_dwg, "run_command", side_effect=fake_run) as run_mock, \
                 mock.patch.object(convert_dwg, "VirtualDisplay") as xvfb_mock:
                result = convert_dwg._convert(dwg, out_dxf, "DXF", "ACAD2018", is_win=True)
                xvfb_mock.assert_not_called()
                self.assertEqual(run_mock.call_args.args[0][-1], "*.dwg")
            self.assertTrue(out_dxf.is_file())
            self.assertEqual(result["platform"], "windows")

    def test_linux_conversion_uses_xvfb(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dwg = _write_dwg(Path(tmp) / "footing.dwg")
            out_dxf = Path(tmp) / "out.dxf"
            fake_ready = {
                "ok": True,
                "error_code": None,
                "platform": "posix",
                "oda_file_converter": "/opt/oda/ODAFileConverter",
                "xvfb": "/usr/bin/Xvfb",
                "xvfb_required": True,
                "message": "ready",
                "hint": None,
            }
            captured_env = {}

            def fake_run(cmd, **kwargs):
                captured_env.update(kwargs.get("env") or {})
                out_dir = Path(cmd[2])
                (out_dir / "source.dxf").write_text("0\nSECTION\n2\nHEADER\n0\nENDSEC\n0\nEOF\n", encoding="utf-8")
                return {"ok": True, "returncode": 0, "stdout": "", "stderr": "", "timed_out": False, "error": None}

            fake_vd = mock.MagicMock()
            fake_vd.__enter__.return_value = ":99"
            fake_vd.__exit__.return_value = False

            with mock.patch.object(convert_dwg, "check_converter_readiness", return_value=fake_ready), \
                 mock.patch.object(convert_dwg, "run_command", side_effect=fake_run), \
                 mock.patch.object(convert_dwg, "VirtualDisplay", return_value=fake_vd) as xvfb_mock:
                result = convert_dwg._convert(dwg, out_dxf, "DXF", "ACAD2018", is_win=False)
                xvfb_mock.assert_called_once_with("/usr/bin/Xvfb")
            self.assertEqual(captured_env.get("DISPLAY"), ":99")
            self.assertEqual(captured_env.get("QT_QPA_PLATFORM"), "xcb")
            self.assertEqual(result["platform"], "posix")


class TestResolveRequest(unittest.TestCase):
    def test_adjacent_single_quoted_paths_with_spaces(self) -> None:
        raw = "'/home/user/input 1.dwg''/home/user/my docs/schedule 2.pdf' detail F3"
        res = resolve_request.resolve(raw)
        self.assertEqual(res["raw_drawing"], "/home/user/input 1.dwg")
        self.assertEqual(res["raw_pdf"], "/home/user/my docs/schedule 2.pdf")
        self.assertEqual(res["prompt"], "detail F3")

    def test_windows_drive_and_unc_paths(self) -> None:
        raw = r'C:\Users\My Name\docs\schedule.pdf \\server\share\cad\footings.dwg create F2'
        res = resolve_request.resolve(raw)
        self.assertEqual(res["raw_pdf"], r"C:\Users\My Name\docs\schedule.pdf")
        self.assertEqual(res["raw_drawing"], r"\\server\share\cad\footings.dwg")
        self.assertEqual(res["prompt"], "create F2")

    def test_relative_paths_with_base_dir(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pdf = _write_pdf(base / "inputs" / "a.pdf")
            dxf = _write_dxf(base / "inputs" / "b.dxf")
            res = resolve_request.resolve("./inputs/a.pdf ./inputs/b.dxf detail F1", base_dir=base)
            self.assertEqual(Path(res["pdf"]), pdf.resolve())
            self.assertEqual(Path(res["drawing"]), dxf.resolve())
            self.assertTrue(res["pdf_exists"])
            self.assertTrue(res["drawing_exists"])


if __name__ == "__main__":
    unittest.main()
