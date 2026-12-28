"""Unit tests for subprocess runner, telemetry, CLI fail-closed behavior, and pipeline safety."""
from __future__ import annotations

import io
import json
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = PROJECT_ROOT / ".opencode" / "tools"
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import extract_inputs  # noqa: E402
import rebar_detailer.__main__ as cli  # noqa: E402
import request_pipeline  # noqa: E402
import subprocess_runner  # noqa: E402
from errors import (  # noqa: E402
    CONVERTER_NOT_FOUND,
    INPUT_FILE_NOT_FOUND,
    INVALID_DWG_DXF,
    INVALID_PDF,
    PYTHON_NOT_FOUND,
    PipelineError,
    exit_code_for,
)
from telemetry import RunMetrics  # noqa: E402


class TestSubprocessRunnerAndTelemetry(unittest.TestCase):
    def test_rejects_shell_string(self) -> None:
        with self.assertRaises(TypeError):
            subprocess_runner.run_command("echo hello")  # type: ignore[arg-type]

    def test_runs_list_args_with_spaces_and_explicit_cwd(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            work = Path(tmp) / "dir with spaces"
            work.mkdir()
            target = work / "hello world.txt"
            target.write_text("ok", encoding="utf-8")
            metrics = RunMetrics()
            res = subprocess_runner.run_command(
                [sys.executable, "-c", "import os, pathlib; print(pathlib.Path('hello world.txt').read_text()); print(os.getcwd())"],
                cwd=work,
                metrics=metrics,
                stage="file_validation_s",
            )
            self.assertTrue(res["ok"])
            self.assertEqual(res["returncode"], 0)
            self.assertIn("ok", res["stdout"])
            self.assertEqual(metrics.failed_command_count, 0)
            self.assertEqual(metrics.command_count, 1)
            self.assertGreaterEqual(metrics.timings["file_validation_s"], 0.0)

    def test_nonzero_exit_increments_failed_command_count(self) -> None:
        metrics = RunMetrics()
        res = subprocess_runner.run_command(
            [sys.executable, "-c", "import sys; sys.stderr.write('err'); sys.exit(7)"],
            metrics=metrics,
        )
        self.assertFalse(res["ok"])
        self.assertEqual(res["returncode"], 7)
        self.assertIn("err", res["stderr"])
        self.assertEqual(metrics.failed_command_count, 1)

    def test_timeout_handled_cleanly(self) -> None:
        metrics = RunMetrics()
        res = subprocess_runner.run_command(
            [sys.executable, "-c", "import time; time.sleep(5)"],
            timeout=0.2,
            metrics=metrics,
        )
        self.assertFalse(res["ok"])
        self.assertTrue(res["timed_out"])
        self.assertIn("timed out", (res["error"] or "").lower())
        self.assertEqual(metrics.failed_command_count, 1)


class TestExecutionSafetyAndCLI(unittest.TestCase):
    def test_assert_not_native_dwg_blocks_ezdxf(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dwg = Path(tmp) / "fake.dxf"
            dwg.write_bytes(b"AC1032" + b"\x00" * 32)
            with self.assertRaises(PipelineError) as ctx:
                request_pipeline._assert_not_native_dwg(dwg)
            self.assertEqual(ctx.exception.code, INVALID_DWG_DXF)

    def test_pipeline_stops_when_pdf_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            dxf = Path(tmp) / "plan.dxf"
            dxf.write_text("0\nSECTION\n2\nHEADER\n0\nENDSEC\n0\nEOF\n", encoding="utf-8")
            with self.assertRaises(PipelineError) as ctx:
                request_pipeline.process_request(Path(tmp) / "missing.pdf", dxf, "detail F1")
            self.assertEqual(ctx.exception.code, INPUT_FILE_NOT_FOUND)
            self.assertFalse(ctx.exception.retryable)

    def test_pipeline_stops_when_dwg_converter_missing(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            pdf = Path(tmp) / "sched.pdf"
            pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
            dwg = Path(tmp) / "plan.dwg"
            dwg.write_bytes(b"AC1032" + b"\x00" * 32)
            with mock.patch("convert_dwg.find_oda", return_value=None):
                with self.assertRaises(PipelineError) as ctx:
                    request_pipeline.process_request(pdf, dwg, "detail F1")
                self.assertEqual(ctx.exception.code, CONVERTER_NOT_FOUND)
                self.assertFalse(ctx.exception.retryable)

    def test_cli_run_stops_on_missing_venv_without_fallback(self) -> None:
        fake_err = {
            "ok": False,
            "error_code": PYTHON_NOT_FOUND,
            "retryable": False,
            "message": "Project venv missing",
            "setup_command": "python3.12 -m venv .venv && .venv/bin/python -m pip install -r requirements.txt",
        }
        buf = io.StringIO()
        with mock.patch.object(cli, "inspect_environment", return_value=fake_err), \
             redirect_stdout(buf):
            code = cli.main(["run", "--pdf", "a.pdf", "--drawing", "b.dxf", "--prompt", "detail F1"])
        self.assertEqual(code, exit_code_for(PYTHON_NOT_FOUND))
        payload = json.loads(buf.getvalue())
        self.assertFalse(payload["ok"])
        self.assertEqual(payload["error_code"], PYTHON_NOT_FOUND)

    def test_cli_preflight_reports_invalid_pdf_without_running_pipeline(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad_pdf = Path(tmp) / "bad.pdf"
            bad_pdf.write_text("not a pdf", encoding="utf-8")
            dxf = Path(tmp) / "plan.dxf"
            dxf.write_text("0\nSECTION\n2\nHEADER\n0\nENDSEC\n0\nEOF\n", encoding="utf-8")
            buf = io.StringIO()
            with redirect_stdout(buf):
                code = cli.main(["preflight", "--pdf", str(bad_pdf), "--drawing", str(dxf)])
            self.assertEqual(code, exit_code_for(INVALID_PDF))
            payload = json.loads(buf.getvalue())
            self.assertFalse(payload["ok"])
            self.assertEqual(payload["error_code"], INVALID_PDF)
            self.assertIn("file_validation_s", payload["timings"])

    def test_cli_run_manual_mode_preserves_drawing_and_reports_timings(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            base = Path(tmp)
            pdf = base / "schedule.pdf"
            pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
            dxf = base / "plan.dxf"
            import ezdxf

            doc = ezdxf.new("R2018")
            msp = doc.modelspace()
            msp.add_lwpolyline([(0, 0), (1500, 0), (1500, 1500), (0, 1500)], close=True, dxfattribs={"layer": "S-FNDN"})
            msp.add_lwpolyline([(550, 550), (950, 550), (950, 950), (550, 950)], close=True, dxfattribs={"layer": "S-COLS"})
            msp.add_text("F1", dxfattribs={"layer": "S-FNDN", "height": 200, "insert": (700, 700)})
            doc.saveas(str(dxf))
            before_bytes = dxf.read_bytes()

            fake_extract = {
                "file": str(pdf),
                "pages": 1,
                "text": "F1 1500 1500 300 T12@150 T12@150 - -",
                "error": None,
                "error_code": None,
                "method": "mock",
                "warnings": [],
                "duration_s": 0.001,
            }
            with mock.patch.object(request_pipeline, "extract_pdf", return_value=fake_extract):
                summary = request_pipeline.process_request(pdf, dxf, "detail F1 cover 50mm")
            try:
                self.assertTrue(summary["ok"])
                self.assertEqual(summary["mode"], "manual_brief")
                self.assertFalse(summary["drawing_modified"])
                self.assertFalse(summary["template_built"])
                self.assertEqual(dxf.read_bytes(), before_bytes)
                self.assertIn("timings", summary)
                self.assertIn("counters", summary)
                self.assertGreater(summary["timings"]["total_pipeline_s"], 0.0)
                self.assertTrue(Path(summary["manual_brief_path"]).is_file())
            finally:
                work_dir = Path(summary.get("work_dir") or "")
                if work_dir.is_dir() and work_dir.name.startswith("plan-F1-"):
                    import shutil
                    shutil.rmtree(work_dir, ignore_errors=True)

    def test_extract_pdf_invalid_returns_error_code(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            bad = Path(tmp) / "corrupt.pdf"
            bad.write_bytes(b"not valid pdf content")
            with mock.patch("extract_inputs.shutil.which", return_value=None):
                info = extract_inputs.extract_pdf(bad)
            self.assertEqual(info["error_code"], INVALID_PDF)
            self.assertEqual(info["text"], "")


if __name__ == "__main__":
    unittest.main()
