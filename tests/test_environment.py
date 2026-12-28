"""Unit tests for cross-platform environment bootstrap and interpreter selection."""
from __future__ import annotations

import json
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

PROJECT_ROOT = Path(__file__).resolve().parent.parent
TOOLS_DIR = PROJECT_ROOT / ".opencode" / "tools"
if str(TOOLS_DIR) not in sys.path:
    sys.path.insert(0, str(TOOLS_DIR))

import env_bootstrap  # noqa: E402
from errors import DEPENDENCY_MISSING, ENVIRONMENT_NOT_READY, PYTHON_NOT_FOUND  # noqa: E402


def _make_fake_repo(base: Path) -> Path:
    (base / ".opencode" / "tools").mkdir(parents=True, exist_ok=True)
    (base / "config.md").write_text("# config\n", encoding="utf-8")
    (base / "requirements.txt").write_text("ezdxf>=1.3.0\npypdf>=4.0.0\n", encoding="utf-8")
    return base


class TestEnvironmentBootstrap(unittest.TestCase):
    def test_detect_shell_windows_powershell(self) -> None:
        shell = env_bootstrap.detect_shell(
            env={"PSModulePath": r"C:\Program Files\PowerShell\Modules", "ComSpec": r"C:\Windows\System32\cmd.exe"},
            is_win=True,
        )
        self.assertEqual(shell["name"], "powershell")

    def test_detect_shell_windows_cmd(self) -> None:
        shell = env_bootstrap.detect_shell(
            env={"ComSpec": r"C:\Windows\System32\cmd.exe"},
            is_win=True,
        )
        self.assertEqual(shell["name"], "cmd")

    def test_detect_shell_linux_bash(self) -> None:
        shell = env_bootstrap.detect_shell(env={"SHELL": "/bin/bash"}, is_win=False)
        self.assertEqual(shell["name"], "bash")

    def test_venv_python_path_windows_vs_linux(self) -> None:
        root = Path("/tmp/fake-repo") if sys.platform != "win32" else Path(r"C:\fake-repo")
        win_py = env_bootstrap.venv_python_path(root, is_win=True)
        lin_py = env_bootstrap.venv_python_path(root, is_win=False)
        self.assertEqual(win_py.parts[-3:], (".venv", "Scripts", "python.exe"))
        self.assertEqual(lin_py.parts[-3:], (".venv", "bin", "python"))

    def test_missing_venv_refuses_global_python_fallback(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_fake_repo(Path(tmp))
            report = env_bootstrap.inspect_environment(
                project_root=root,
                allow_system_python=False,
                env={},
                platform_name="Linux",
            )
            self.assertFalse(report["ok"])
            self.assertEqual(report["error_code"], PYTHON_NOT_FOUND)
            self.assertFalse(report["retryable"])
            self.assertIsNone(report["python"]["executable"])
            self.assertIn("uv python install 3.12", report["setup_command"])
            self.assertIn("uv sync --python 3.12", report["setup_command"])

    def test_missing_venv_windows_setup_command(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_fake_repo(Path(tmp))
            report = env_bootstrap.inspect_environment(
                project_root=root,
                allow_system_python=False,
                env={"PSModulePath": "C:\\Modules"},
                platform_name="Windows",
            )
            self.assertFalse(report["ok"])
            self.assertEqual(report["error_code"], PYTHON_NOT_FOUND)
            self.assertEqual(report["platform"]["system"], "Windows")
            self.assertIn("uv python install 3.12", report["setup_command"])
            self.assertIn("uv sync --python 3.12", report["setup_command"])

    def test_explicit_system_python_opt_in(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_fake_repo(Path(tmp))
            with mock.patch.object(
                env_bootstrap,
                "_check_python_and_deps_local",
                return_value={
                    "version": "3.12.3",
                    "version_tuple": [3, 12, 3],
                    "installed": {"ezdxf": "1.4.0", "pypdf": "5.0.0"},
                    "missing": [],
                },
            ):
                report = env_bootstrap.inspect_environment(
                    project_root=root,
                    env={env_bootstrap.ALLOW_SYSTEM_ENV: "1"},
                    platform_name="Linux",
                )
            self.assertTrue(report["ok"])
            self.assertEqual(report["python"]["source"], "system_explicit")
            self.assertTrue(report["python"]["is_recommended"])
            self.assertIn("environment_bootstrap_s", report["timings"])
            self.assertIn("dependency_validation_s", report["timings"])

    def test_invalid_project_root(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            report = env_bootstrap.inspect_environment(
                project_root=Path(tmp) / "does-not-exist",
                allow_system_python=False,
                platform_name="Linux",
            )
            self.assertFalse(report["ok"])
            self.assertEqual(report["error_code"], ENVIRONMENT_NOT_READY)
            self.assertFalse(report["working_dir_valid"])

    def test_unsupported_python_version_rejected(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_fake_repo(Path(tmp))
            fake_py = env_bootstrap.venv_python_path(root, is_win=False)
            fake_py.parent.mkdir(parents=True, exist_ok=True)
            fake_py.write_text("", encoding="utf-8")

            with mock.patch.object(
                env_bootstrap,
                "_check_python_and_deps_subprocess",
                return_value={
                    "version": "3.9.18",
                    "version_tuple": [3, 9, 18],
                    "installed": {"ezdxf": "1.3.0", "pypdf": "4.0.0"},
                    "missing": [],
                },
            ) as probe_mock:
                report = env_bootstrap.inspect_environment(
                    project_root=root,
                    env={},
                    platform_name="Linux",
                )
                self.assertEqual(probe_mock.call_args.args[0], str(fake_py))
            self.assertFalse(report["ok"])
            self.assertEqual(report["error_code"], ENVIRONMENT_NOT_READY)
            self.assertFalse(report["python"]["version_ok"])

    def test_missing_dependency_reported_with_exact_interpreter(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = _make_fake_repo(Path(tmp))
            fake_py = env_bootstrap.venv_python_path(root, is_win=False)
            fake_py.parent.mkdir(parents=True, exist_ok=True)
            fake_py.write_text("", encoding="utf-8")

            with mock.patch.object(
                env_bootstrap,
                "_check_python_and_deps_subprocess",
                return_value={
                    "version": "3.12.3",
                    "version_tuple": [3, 12, 3],
                    "installed": {"pypdf": "4.2.0"},
                    "missing": [{"package": "ezdxf", "required": ">=1.3.0", "installed": None}],
                },
            ):
                report = env_bootstrap.inspect_environment(
                    project_root=root,
                    env={},
                    platform_name="Linux",
                )
            self.assertFalse(report["ok"])
            self.assertEqual(report["error_code"], DEPENDENCY_MISSING)
            self.assertEqual(report["python"]["executable"], str(fake_py))
            self.assertEqual(report["dependencies"]["missing"][0]["package"], "ezdxf")
            self.assertEqual(report["setup_command"], "uv sync")


if __name__ == "__main__":
    unittest.main()
