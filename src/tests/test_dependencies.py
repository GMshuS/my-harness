"""运行环境依赖探测用例：.venv 解释器可用性探测与结构化报告。

依赖改由 `.venv` 承载（F-5），不再依赖 `scripts/_vendor`；本机 Python 版本与
rpds ABI 不影响探测本身，因此用例通过替身隔离子进程，不连真实网络与安装动作。
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401  路径注入（scripts）

import bootstrap
import dependencies


class VenvProbeTests(unittest.TestCase):
    """available：只探测 .venv，不安装、不联网。"""

    def test_venv_paths_are_derived_from_base(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            self.assertEqual(dependencies.venv_dir(base), bootstrap.venv_dir(base))
            self.assertEqual(
                dependencies.interpreter(base), bootstrap.venv_python(base)
            )

    def test_missing_venv_is_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            self.assertFalse(dependencies.available(Path(temp) / "absent-base"))

    def test_probe_uses_venv_interpreter_and_imports_dependencies(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            # 用真实存在的解释器替身，先通过 is_file() 守卫再断言探测命令。
            interpreter = Path(sys.executable)
            with (
                mock.patch.object(
                    dependencies, "interpreter", return_value=interpreter
                ),
                mock.patch(
                    "bootstrap.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 0),
                ) as probe,
            ):
                self.assertTrue(dependencies.available(base))
            command = probe.call_args.args[0]
            self.assertEqual(command[0], str(interpreter))
            self.assertIn("-c", command)
            self.assertNotIn("-I", command)
            self.assertIn("yaml", command[-1])
            self.assertIn("jsonschema", command[-1])

    def test_probe_failure_and_timeout_are_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            base = Path(temp)
            with (
                mock.patch.object(
                    dependencies, "interpreter", return_value=Path(sys.executable)
                ),
                mock.patch(
                    "bootstrap.subprocess.run",
                    return_value=subprocess.CompletedProcess([], 1),
                ),
            ):
                self.assertFalse(dependencies.available(base))
            with (
                mock.patch.object(
                    dependencies, "interpreter", return_value=Path(sys.executable)
                ),
                mock.patch(
                    "bootstrap.subprocess.run",
                    side_effect=subprocess.TimeoutExpired(cmd="probe", timeout=1),
                ),
            ):
                self.assertFalse(dependencies.available(base))


class ReportTests(unittest.TestCase):
    """report：供 doctor 复用的探测摘要。"""

    def test_report_lists_modules_and_verdict(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            payload = dependencies.report(Path(temp))
        self.assertEqual(payload["modules"], list(dependencies.REQUIRED_MODULES))
        self.assertFalse(payload["available"], "临时基地无 .venv，探测应为不可用")
        self.assertEqual(payload["version"], sys.version.split()[0])
        self.assertTrue(str(payload["venv"]).endswith(".venv"))


if __name__ == "__main__":
    unittest.main()
