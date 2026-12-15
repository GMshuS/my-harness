"""bootstrap 引导层用例：venv 定位、决策分流、失败 reasonCode 与防循环。

外部子进程 / 文件系统通过 ``BootstrapHooks`` 注入替身隔离，不创建真实 .venv、
不触发真实 pip 安装；仅跨平台路径与环境变量解析使用受控 patch。
"""

from __future__ import annotations

import io
import json
import os
import subprocess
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
    probe: bool = True,
    create_error: OSError | RuntimeError | None = None,
    install_error: OSError | RuntimeError | None = None,
    install_errors: list[OSError | RuntimeError | None] | None = None,
    reexec_code: int = 0,
) -> tuple[bootstrap.BootstrapHooks, dict[str, list[object]]]:
    """构造记录调用的引导替身。

    Args:
        exists: 解释器文件是否存在的返回值。
        probe: 依赖探测（probe_dependencies）的返回值。
        create_error: create_venv 抛出的异常（可选）。
        install_error: install_requirements 每次调用都抛出的异常（可选）。
        install_errors: 按调用次序消费的异常清单；某项为 None 表示该次成功
            （用于模拟「先对齐失败、重建后成功」）。
        reexec_code: reexec 返回的退出码。

    Returns:
        ``(hooks, calls)``，calls 记录各执行点的入参。
    """
    calls: dict[str, list[object]] = {
        "venv_exists": [],
        "probe": [],
        "create_venv": [],
        "install": [],
        "reexec": [],
    }
    pending_errors = list(install_errors) if install_errors is not None else None

    def venv_exists(path: Path) -> bool:
        calls["venv_exists"].append(path)
        return exists

    def probe_dependencies(path: Path) -> bool:
        calls["probe"].append(path)
        return probe

    def create_venv(path: Path) -> Path:
        calls["create_venv"].append(path)
        if create_error is not None:
            raise create_error
        return bootstrap.venv_python(path.parent)

    def install(python: Path, requirements: Path) -> None:
        calls["install"].append((python, requirements))
        if pending_errors is not None:
            error = pending_errors.pop(0) if pending_errors else None
            if error is not None:
                raise error
            return
        if install_error is not None:
            raise install_error

    def reexec(python: Path, argv: tuple[str, ...]) -> int:
        calls["reexec"].append((python, tuple(argv)))
        return reexec_code

    hooks = bootstrap.BootstrapHooks(
        venv_exists, probe_dependencies, create_venv, install, reexec
    )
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
                    bootstrap.base_dir(), (Path(temp) / ".my-harness").resolve()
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
        self.base = Path(tempfile.gettempdir()) / "my-harness-bootstrap-test"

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


class BootstrapDecisionTests(unittest.TestCase):
    """半坏 venv：install / update 对齐依赖，其他命令以依赖缺失阻断。"""

    def setUp(self) -> None:
        self.base = Path(tempfile.gettempdir()) / "my-harness-bootstrap-decision-test"

    def test_half_broken_venv_aligns_for_install_and_blocks_others(self) -> None:
        blocked_hooks, blocked_calls = make_hooks(exists=True, probe=False)

        blocked = bootstrap.run_bootstrap(("doctor",), self.base, blocked_hooks)

        self.assertEqual(blocked.result, bootstrap.RESULT_BLOCKED)
        self.assertEqual(blocked.reason, bootstrap.REASON_RUNTIME_DEPENDENCIES_MISSING)
        self.assertEqual(blocked.exit_code, bootstrap.EXIT_BLOCKED)
        self.assertIn("install", blocked.data["hint"])
        self.assertEqual(blocked_calls["install"], [])
        self.assertEqual(blocked_calls["reexec"], [])

        install_hooks, install_calls = make_hooks(exists=True, probe=False)

        result = bootstrap.run_bootstrap(("install",), self.base, install_hooks)

        self.assertEqual(result.result, bootstrap.RESULT_READY)
        self.assertEqual(
            install_calls["install"],
            [(bootstrap.venv_python(self.base), bootstrap.REQUIREMENTS_FILE)],
            "半坏 venv 的 install 必须先对齐依赖",
        )
        self.assertEqual(len(install_calls["reexec"]), 1)
        self.assertEqual(install_calls["create_venv"], [], "不得重建已存在的 venv")


class VenvRebuildTests(unittest.TestCase):
    """venv 无 pip（对齐不可行）：install / update 重建 venv，其它命令仍阻断。"""

    def setUp(self) -> None:
        self.base = Path(tempfile.gettempdir()) / "my-harness-bootstrap-rebuild-test"

    def test_install_rebuilds_venv_when_alignment_fails(self) -> None:
        hooks, calls = make_hooks(
            exists=True,
            probe=False,
            install_errors=[RuntimeError("pip_install_failed"), None],
        )

        result = bootstrap.run_bootstrap(
            ("install", "--tools", "opencode"), self.base, hooks
        )

        self.assertEqual(result.result, bootstrap.RESULT_BOOTSTRAPPED)
        self.assertIsNone(result.reason)
        self.assertEqual(result.exit_code, 0)
        self.assertEqual(result.data["hint"], "")
        self.assertEqual(
            calls["create_venv"],
            [bootstrap.venv_dir(self.base)],
            "pip 不可用（无法对齐）必须重建 venv",
        )
        self.assertEqual(len(calls["install"]), 2, "重建后必须重新对齐一次依赖")
        self.assertEqual(
            calls["reexec"],
            [
                (
                    bootstrap.venv_python(self.base),
                    ("install", "--tools", "opencode"),
                )
            ],
        )

    def test_update_rebuilds_venv_when_alignment_fails(self) -> None:
        hooks, calls = make_hooks(
            exists=True,
            probe=False,
            install_errors=[RuntimeError("pip_install_failed"), None],
        )

        result = bootstrap.run_bootstrap(("update",), self.base, hooks)

        self.assertEqual(result.result, bootstrap.RESULT_BOOTSTRAPPED)
        self.assertEqual(calls["create_venv"], [bootstrap.venv_dir(self.base)])
        self.assertEqual(len(calls["install"]), 2)
        self.assertEqual(
            calls["reexec"], [(bootstrap.venv_python(self.base), ("update",))]
        )

    def test_other_commands_stay_blocked_without_rebuild(self) -> None:
        hooks, calls = make_hooks(
            exists=True,
            probe=False,
            install_errors=[RuntimeError("pip_install_failed")],
        )

        result = bootstrap.run_bootstrap(("doctor",), self.base, hooks)

        self.assertEqual(result.result, bootstrap.RESULT_BLOCKED)
        self.assertEqual(result.reason, bootstrap.REASON_RUNTIME_DEPENDENCIES_MISSING)
        self.assertEqual(result.exit_code, bootstrap.EXIT_BLOCKED)
        self.assertIn("install", result.data["hint"])
        self.assertEqual(calls["install"], [], "非 install / update 不得隐式安装")
        self.assertEqual(calls["create_venv"], [], "非 install / update 不得重建 venv")
        self.assertEqual(calls["reexec"], [])

    def test_rebuild_failure_reports_bootstrap_failed(self) -> None:
        hooks, calls = make_hooks(
            exists=True,
            probe=False,
            create_error=PermissionError("denied"),
            install_errors=[RuntimeError("pip_install_failed")],
        )

        result = bootstrap.run_bootstrap(("install",), self.base, hooks)

        self.assertEqual(result.result, bootstrap.RESULT_BLOCKED)
        self.assertEqual(result.reason, "bootstrap_failed:permission_denied")
        self.assertEqual(result.exit_code, bootstrap.EXIT_BLOCKED)
        self.assertEqual(calls["reexec"], [], "重建失败不得 re-exec 业务命令")

    def test_rebuild_then_realign_failure_blocks(self) -> None:
        hooks, calls = make_hooks(
            exists=True,
            probe=False,
            install_errors=[
                RuntimeError("pip_install_failed"),
                RuntimeError("pip_install_failed"),
            ],
        )

        result = bootstrap.run_bootstrap(("install",), self.base, hooks)

        self.assertEqual(result.result, bootstrap.RESULT_BLOCKED)
        self.assertEqual(result.reason, "bootstrap_failed:pip_install_failed")
        self.assertEqual(calls["create_venv"], [bootstrap.venv_dir(self.base)])
        self.assertEqual(len(calls["install"]), 2)
        self.assertEqual(calls["reexec"], [])

    def test_usable_venv_alignment_failure_does_not_rebuild(self) -> None:
        # venv 本身可用（依赖可导入）时，对齐失败多为网络 / 权限等外部原因，
        # 不允许因此重建可用的运行环境（会清空用户现成依赖）。
        hooks, calls = make_hooks(
            exists=True,
            probe=True,
            install_errors=[RuntimeError("pip_install_failed")],
        )

        result = bootstrap.run_bootstrap(
            ("install",), self.base, hooks, align_existing=True
        )

        self.assertEqual(result.result, bootstrap.RESULT_BLOCKED)
        self.assertEqual(result.reason, "bootstrap_failed:pip_install_failed")
        self.assertEqual(calls["create_venv"], [], "可用 venv 不得因对齐失败而重建")
        self.assertEqual(len(calls["install"]), 1)


class VenvRecreateTests(unittest.TestCase):
    """真实重建：无 pip 的半坏 venv 经 ``_create_venv`` 原地重建后 pip 可用。"""

    def test_create_venv_repairs_half_broken_venv(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            with patch.dict(os.environ, {bootstrap.HOME_ENV: temp}):
                venv_path = bootstrap.venv_dir(bootstrap.base_dir())
                import venv

                venv.EnvBuilder(with_pip=False).create(venv_path)
                python = bootstrap.venv_python(venv_path.parent)
                before = subprocess.run(
                    [str(python), "-m", "pip", "--version"],
                    capture_output=True,
                    check=False,
                )
                self.assertNotEqual(
                    before.returncode, 0, "前置状态必须是 pip 不可用的半坏 venv"
                )
                self.assertFalse(bootstrap.probe_interpreter(python))

                rebuilt = bootstrap._create_venv(venv_path)

                self.assertEqual(rebuilt, python)
                after = subprocess.run(
                    [str(python), "-m", "pip", "--version"],
                    capture_output=True,
                    text=True,
                    check=False,
                )
                self.assertEqual(after.returncode, 0, after.stderr)


class BootstrapMainTests(unittest.TestCase):
    """main 入口：blocked 时输出单行协议 JSON。"""

    def test_blocked_emits_single_line_json(self) -> None:
        base = Path(tempfile.gettempdir()) / "my-harness-bootstrap-main-test"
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
