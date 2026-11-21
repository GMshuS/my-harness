"""bootstrap 引导层用例：venv 定位、决策分流、失败 reasonCode 与防循环。

外部子进程 / 文件系统通过 ``BootstrapHooks`` 注入替身隔离，不创建真实 .venv、
不触发真实 pip 安装；仅跨平台路径与环境变量解析使用受控 patch。
"""

from __future__ import annotations

import io
import json
import os
import sys
import tempfile
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

import _bootstrap  # noqa: F401  路径注入（scripts）
import bootstrap

SCRIPTS_DIR = Path(bootstrap.__file__).resolve().parent
SRC_DIR = SCRIPTS_DIR.parent


def make_hooks(
    *,
    exists: bool = False,
    create_error: OSError | RuntimeError | None = None,
    install_error: OSError | RuntimeError | None = None,
    reexec_code: int = 0,
) -> tuple[bootstrap.BootstrapHooks, dict[str, list[object]]]:
    """构造记录调用的引导替身。

    Args:
        exists: venv_exists 的返回值。
        create_error: create_venv 抛出的异常（可选）。
        install_error: install_requirements 抛出的异常（可选）。
        reexec_code: reexec 返回的退出码。

    Returns:
        ``(hooks, calls)``，calls 记录各执行点的入参。
    """
    calls: dict[str, list[object]] = {
        "venv_exists": [],
        "create_venv": [],
        "install": [],
        "reexec": [],
    }

    def venv_exists(path: Path) -> bool:
        calls["venv_exists"].append(path)
        return exists

    def create_venv(path: Path) -> Path:
        calls["create_venv"].append(path)
        if create_error is not None:
            raise create_error
        return bootstrap.venv_python(path.parent)

    def install(python: Path, requirements: Path) -> None:
        calls["install"].append((python, requirements))
        if install_error is not None:
            raise install_error

    def reexec(python: Path, argv: tuple[str, ...]) -> int:
        calls["reexec"].append((python, tuple(argv)))
        return reexec_code

    hooks = bootstrap.BootstrapHooks(venv_exists, create_venv, install, reexec)
    return hooks, calls


class BootstrapPathTests(unittest.TestCase):
    """venv 路径与环境变量解析。"""

    def test_venv_python_windows_uses_scripts(self) -> None:
        with patch.object(bootstrap, "os", SimpleNamespace(name="nt")):
            path = bootstrap.venv_python(Path("C:/base"))
        self.assertEqual(path.parts[-3:], (".venv", "Scripts", "python.exe"))

    def test_venv_python_posix_uses_bin(self) -> None:
        with patch.object(bootstrap, "os", SimpleNamespace(name="posix")):
            path = bootstrap.venv_python(Path("/base"))
        self.assertEqual(path.parts[-3:], (".venv", "bin", "python"))

    def test_base_dir_prefers_env_override(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {bootstrap.HOME_ENV: temp}):
                self.assertEqual(
                    bootstrap.base_dir(), (Path(temp) / ".zmcpz-harness").resolve()
                )

    def test_command_of_skips_value_flags(self) -> None:
        self.assertEqual(
            bootstrap.command_of(("--workspace", "/tmp", "install")), "install"
        )
        self.assertEqual(bootstrap.command_of(("--json", "doctor")), "doctor")
        self.assertEqual(bootstrap.command_of(("--log-level", "debug")), "")

    def test_is_help_request(self) -> None:
        self.assertTrue(bootstrap.is_help_request(()))
        self.assertTrue(bootstrap.is_help_request(("--help",)))
        self.assertTrue(bootstrap.is_help_request(("--workspace", "/tmp", "-h")))
        self.assertFalse(bootstrap.is_help_request(("install",)))


class BootstrapTests(unittest.TestCase):
    """决策分流：venv 缺失、已就绪、引导安装与失败 reasonCode。"""

    def setUp(self) -> None:
        self.base = Path(tempfile.gettempdir()) / "zmcpz-bootstrap-test"

    def test_non_install_blocked_when_venv_missing(self) -> None:
        hooks, calls = make_hooks(exists=False)
        result = bootstrap.run_bootstrap(("doctor",), self.base, hooks)
        self.assertEqual(result.result, bootstrap.RESULT_BLOCKED)
        self.assertEqual(result.reason, bootstrap.REASON_VENV_REQUIRED)
        self.assertEqual(result.exit_code, bootstrap.EXIT_BLOCKED)
        for key in ("venv", "python", "hint"):
            self.assertIn(key, result.data)
        self.assertEqual(calls["create_venv"], [])
        self.assertEqual(calls["install"], [])
        self.assertEqual(calls["reexec"], [])

    def test_install_bootstraps_then_reexecs(self) -> None:
        hooks, calls = make_hooks(exists=False, reexec_code=0)
        result = bootstrap.run_bootstrap(
            ("install", "--tools", "codex"), self.base, hooks
        )
        self.assertEqual(result.result, bootstrap.RESULT_BOOTSTRAPPED)
        self.assertIsNone(result.reason)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(calls["create_venv"], [bootstrap.venv_dir(self.base)])
        self.assertEqual(
            calls["install"],
            [(bootstrap.venv_python(self.base), bootstrap.REQUIREMENTS_FILE)],
        )
        self.assertEqual(
            calls["reexec"],
            [(bootstrap.venv_python(self.base), ("install", "--tools", "codex"))],
        )

    def test_existing_venv_reexecs_without_install(self) -> None:
        hooks, calls = make_hooks(exists=True)
        result = bootstrap.run_bootstrap(("doctor",), self.base, hooks)
        self.assertEqual(result.result, bootstrap.RESULT_READY)
        self.assertEqual(calls["create_venv"], [])
        self.assertEqual(calls["install"], [])
        self.assertEqual(
            calls["reexec"], [(bootstrap.venv_python(self.base), ("doctor",))]
        )

    def test_inside_venv_skips_bootstrap(self) -> None:
        hooks, calls = make_hooks(exists=False)
        result = bootstrap.run_bootstrap(("install",), self.base, hooks, in_venv=True)
        self.assertEqual(result.result, bootstrap.RESULT_READY)
        self.assertEqual(calls["venv_exists"], [])
        self.assertEqual(calls["create_venv"], [])
        self.assertEqual(calls["reexec"], [])

    def test_help_uses_system_python(self) -> None:
        hooks, calls = make_hooks(exists=False)
        result = bootstrap.run_bootstrap(("--help",), self.base, hooks)
        self.assertEqual(result.result, bootstrap.RESULT_READY)
        self.assertEqual(calls["reexec"], [(Path(sys.executable), ("--help",))])
        self.assertEqual(calls["create_venv"], [])

    def test_create_venv_permission_error_maps_reason(self) -> None:
        hooks, _ = make_hooks(exists=False, create_error=PermissionError("denied"))
        result = bootstrap.run_bootstrap(("install",), self.base, hooks)
        self.assertEqual(result.result, bootstrap.RESULT_BLOCKED)
        self.assertEqual(result.reason, "bootstrap_failed:permission_denied")
        self.assertEqual(result.exit_code, bootstrap.EXIT_BLOCKED)

    def test_install_failure_maps_reason(self) -> None:
        hooks, _ = make_hooks(
            exists=False, install_error=RuntimeError("pip_install_failed")
        )
        result = bootstrap.run_bootstrap(("install",), self.base, hooks)
        self.assertEqual(result.result, bootstrap.RESULT_BLOCKED)
        self.assertEqual(result.reason, "bootstrap_failed:pip_install_failed")


class BootstrapMainTests(unittest.TestCase):
    """main 入口：blocked 时输出单行协议 JSON。"""

    def test_blocked_emits_single_line_json(self) -> None:
        base = Path(tempfile.gettempdir()) / "zmcpz-bootstrap-main-test"
        hooks, _ = make_hooks(exists=False)
        buffer = io.StringIO()
        with (
            patch.object(bootstrap, "base_dir", return_value=base),
            patch.object(bootstrap, "default_hooks", return_value=hooks),
            patch.object(bootstrap, "running_in_venv", return_value=False),
            redirect_stdout(buffer),
        ):
            code = bootstrap.main(("doctor",))
        self.assertEqual(code, bootstrap.EXIT_BLOCKED)
        lines = buffer.getvalue().splitlines()
        self.assertEqual(len(lines), 1)
        payload = json.loads(lines[0])
        self.assertEqual(payload["schemaVersion"], 1)
        self.assertEqual(payload["operation"], "doctor")
        self.assertEqual(payload["status"], "blocked")
        self.assertEqual(payload["reasonCodes"], [bootstrap.REASON_VENV_REQUIRED])
        self.assertEqual(payload["data"]["venv"], str(bootstrap.venv_dir(base)))


if __name__ == "__main__":
    unittest.main()
