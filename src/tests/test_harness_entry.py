"""入口体系与命令协议用例：入口三件套布局、component 协议、退出码与目录守卫。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401  路径注入（scripts）

SRC_DIR = Path(__file__).resolve().parents[1]
HARNESS_PY = SRC_DIR / "scripts" / "harness.py"
SCRIPTS_DIR = SRC_DIR / "scripts"
ENTRY_FILES = (
    "zmcpz-harness",
    "zmcpz-harness.cmd",
    "zmcpz-harness.ps1",
    "install.cmd",
    "update.cmd",
    "uninstall.cmd",
)
SHORTCUTS = {
    "install.cmd": "install",
    "update.cmd": "update",
    "uninstall.cmd": "uninstall",
}
TEXT_SUFFIXES = {".py", ".md", ".yaml", ".yml", ".json", ".cmd", ".ps1", ".sh"}
SCANNED_DIRS = ("scripts", "tests", "adapters", "agents", "templates", "config", "docs")
# 分片拼接：本文件自身也不得出现历史实现目录写法，交付前全仓库检索该串应为空。
LEGACY_DIR_TOKEN = "l" + "ib/"
LEGACY_DIR_NAME = "l" + "ib"
SKIPPED_DIR_NAMES = {"_vendor", "__pycache__"}
SUBCOMMANDS = (
    "component",
    "install",
    "update",
    "uninstall",
    "rollback",
    "init",
    "templates",
    "config",
    "doctor",
)


def scanned_files() -> list[Path]:
    """列出需要参与目录守卫扫描的文件。

    Returns:
        入口脚本与 src 下文本文档（跳过内嵌依赖与缓存目录）。
    """
    files = [SRC_DIR / name for name in ENTRY_FILES]
    for directory in SCANNED_DIRS:
        for path in (SRC_DIR / directory).rglob("*"):
            if not path.is_file():
                continue
            if SKIPPED_DIR_NAMES & set(path.parts):
                continue
            if path.suffix in TEXT_SUFFIXES or path.name == "zmcpz-harness":
                files.append(path)
    return [path for path in files if path.is_file()]


class HarnessProtocolTests(unittest.TestCase):
    """命令行协议：stdout 为 JSON、退出码按约定返回。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.workspace = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def run_harness(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        """以子进程运行入口脚本。

        Args:
            arguments: 传给 harness.py 的完整参数（含操作与操作参数）。

        Returns:
            带 UTF-8 解码输出的完成结果。
        """
        return subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(HARNESS_PY),
                *arguments,
                "--workspace",
                str(self.workspace),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_component_command_returns_json_and_exit_0(self) -> None:
        completed = self.run_harness("component", "需求 A/B")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["schemaVersion"], 1)
        self.assertEqual(payload["operation"], "component")
        self.assertEqual(payload["status"], "passed")
        self.assertEqual(payload["reasonCodes"], [])
        self.assertEqual(payload["data"]["component"], "需求 A_B")

    def test_component_command_normalizes_windows_reserved_name(self) -> None:
        completed = self.run_harness("component", "con.txt")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["data"]["component"], "_con.txt")

    def test_invalid_component_returns_blocked_exit_2(self) -> None:
        completed = self.run_harness("component", "..")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "blocked")
        self.assertEqual(payload["reasonCodes"], ["invalid_component"])

    def test_unknown_operation_returns_blocked_exit_2(self) -> None:
        completed = self.run_harness("no-such-operation")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "blocked")
        # 子命令名由 argparse 校验，非法命令名统一归入 invalid_arguments。
        self.assertTrue(payload["reasonCodes"][0].startswith("invalid_arguments"))

    def test_excluded_operation_reports_unavailable(self) -> None:
        # 八个命令已全部接入（E-2/F-1/G-1 完成）；此处改用设计明确不实现的命令。
        completed = self.run_harness("digest")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["operation"], "digest")
        self.assertTrue(payload["reasonCodes"][0].startswith("operation_unavailable"))

    def test_invalid_arguments_return_blocked_json(self) -> None:
        completed = self.run_harness("component", "x", "--no-such-flag")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "blocked")
        self.assertTrue(payload["reasonCodes"][0].startswith("invalid_arguments"))


class CliSubcommandTests(unittest.TestCase):
    """子命令化：总帮助、独立帮助、全局参数位置与稳定 reasonCode。"""

    def run_cli(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        """以子进程运行 harness，参数原样透传。

        Args:
            arguments: 传给 harness.py 的参数。

        Returns:
            带 UTF-8 解码输出的完成结果。
        """
        return subprocess.run(
            [sys.executable, "-X", "utf8", str(HARNESS_PY), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_help_lists_all_subcommands(self) -> None:
        completed = self.run_cli("--help")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        for name in SUBCOMMANDS:
            self.assertIn(name, completed.stdout, "总帮助缺少子命令： " + name)
        self.assertIn("zmcpz-harness", completed.stdout)
        self.assertIn("precheck-product", completed.stdout, "不可用命令应在总帮助标注")

    def test_no_subcommand_prints_help_and_exit_0(self) -> None:
        completed = self.run_cli()
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("可用子命令", completed.stdout)

    def test_subcommand_help_is_independent(self) -> None:
        install_help = self.run_cli("install", "--help").stdout
        init_help = self.run_cli("init", "--help").stdout
        self.assertIn("--tools", install_help)
        self.assertNotIn("--template-dev", install_help)
        self.assertIn("--template-dev", init_help)
        self.assertNotIn("--tools", init_help)
        self.assertIn("调用：install", install_help)
        self.assertIn("退出码", init_help)

    def test_global_arguments_after_subcommand_are_accepted(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            completed = self.run_cli("component", "需求 A/B", "--workspace", temp)
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertEqual(json.loads(completed.stdout)["data"]["component"], "需求 A_B")

    def test_global_arguments_before_subcommand_are_not_overridden(self) -> None:
        # 全局参数写在子命令前时，子命令缺省不得冲掉已解析值（M-001）。
        with tempfile.TemporaryDirectory() as temp:
            completed = self.run_cli("--workspace", temp, "component", "需求 A/B")
            self.assertEqual(completed.returncode, 0, completed.stderr)
            self.assertEqual(
                json.loads(completed.stdout)["data"]["component"], "需求 A_B"
            )

    def test_json_before_subcommand_forces_json_mode_in_tty(self) -> None:
        # TTY 场景下 --json 前置必须强制 JSON，不得退化为 human 摘要（M-001）。
        import harness
        import render

        parser = harness.build_parser()
        args = parser.parse_args(["--json", "component", "x"])
        self.assertTrue(args.json)
        mode = render.MODE_JSON if args.json else render.MODE_AUTO
        self.assertEqual(render.resolve_mode(mode, tty=True, env={}), render.MODE_JSON)

    def test_log_level_before_subcommand_is_not_reset(self) -> None:
        # --log-level 写在子命令前时不得被子命令缺省 info 覆盖（M-001）。
        import harness

        parser = harness.build_parser()
        args = parser.parse_args(["--log-level", "debug", "component", "x"])
        self.assertEqual(args.log_level, "debug")

    def test_unknown_subcommand_returns_blocked_json(self) -> None:
        completed = self.run_cli("no-such-command")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "blocked")
        self.assertTrue(payload["reasonCodes"][0].startswith("invalid_arguments"))

    def test_unavailable_subcommand_keeps_stable_reason_code(self) -> None:
        completed = self.run_cli("precheck-product")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["operation"], "precheck-product")
        self.assertTrue(payload["reasonCodes"][0].startswith("operation_unavailable"))


class GuidedReplayTests(unittest.TestCase):
    """DecisionRequired → TTY 引导 → handler 重放的异常路径健壮性。"""

    def test_decision_required_guide_replay_does_not_secondary_crash(self) -> None:
        """install 缺 --tools 触发 DecisionRequired，引导补参后记录 guide 日志
        不得因字段不匹配二次崩溃、遮盖原始业务错误；重放应正常完成。"""
        import argparse
        import io
        import os
        from unittest import mock

        import harness
        import logging_setup
        from common import DecisionRequired

        error = DecisionRequired(
            "select_tool_required: opencode",
            data={"kind": "tools", "choices": ["opencode"], "multi": True},
        )
        dispatch_calls: list[int] = []

        def fake_dispatch(args: argparse.Namespace) -> dict[str, object]:
            dispatch_calls.append(1)
            if len(dispatch_calls) == 1:
                raise error
            return {"tools": ["opencode"]}

        retry = argparse.Namespace(
            operation="install",
            tools="opencode",
            agent=None,
            argument=None,
            package=None,
            workspace=None,
            force=False,
            dry_run=False,
            json=False,
            verbose=False,
            log_level="info",
        )

        with tempfile.TemporaryDirectory() as temp:
            env = {logging_setup.HOME_ENV: temp}
            with (
                mock.patch.dict(os.environ, env),
                mock.patch.object(harness, "dispatch", side_effect=fake_dispatch),
                mock.patch.object(harness.tty_guide, "can_guide", return_value=True),
                mock.patch.object(harness.tty_guide, "guide", return_value=retry),
                mock.patch.object(sys, "stdout", io.StringIO()),
                mock.patch.object(sys, "stderr", io.StringIO()),
            ):
                code = harness.main(["install"])

            self.assertEqual(code, 0, "引导重放后应正常结束而非二次崩溃")
            self.assertEqual(len(dispatch_calls), 2, "DecisionRequired 后应重放一次 handler")
            log_dir = (
                Path(temp) / logging_setup.BASE_DIR_NAME / logging_setup.LOGS_DIR_NAME
            )
            log_files = list(log_dir.glob("install-*.jsonl"))
            self.assertEqual(len(log_files), 1)
            events = [
                json.loads(line)
                for line in log_files[0].read_text(encoding="utf-8").splitlines()
            ]
            guide_events = [event for event in events if event["phase"] == "guide"]
            self.assertEqual(len(guide_events), 1)
            self.assertEqual(guide_events[0]["status"], "retry")
            self.assertEqual(set(guide_events[0]), set(logging_setup.LOG_FIELDS))


class LayoutGuardTests(unittest.TestCase):
    """目录守卫：入口齐全、实现目录为 scripts、无历史目录写法。"""

    def test_layout_has_scripts_and_no_lib_paths(self) -> None:
        for name in ENTRY_FILES:
            self.assertTrue((SRC_DIR / name).is_file(), "缺少入口文件： " + name)
        self.assertTrue(HARNESS_PY.is_file(), "缺少实现入口 src/scripts/harness.py")
        self.assertFalse(
            (SRC_DIR / LEGACY_DIR_NAME).exists(), "src 下不得存在历史实现目录 " + LEGACY_DIR_NAME
        )
        offenders = [
            str(path)
            for path in scanned_files()
            if LEGACY_DIR_TOKEN in path.read_text(encoding="utf-8")
        ]
        self.assertEqual(offenders, [], "以下文件仍残留历史目录写法： " + ", ".join(offenders))

    def test_entry_scripts_forward_to_scripts_harness_py(self) -> None:
        expected = {
            "zmcpz-harness": "scripts/harness.py",
            "zmcpz-harness.cmd": "scripts\\harness.py",
            "zmcpz-harness.ps1": "scripts\\harness.py",
        }
        for name, needle in expected.items():
            text = (SRC_DIR / name).read_text(encoding="utf-8")
            self.assertIn(needle, text, name + " 必须转发到 scripts 下的实现入口")

    def test_shortcut_scripts_forward_their_operation(self) -> None:
        for name, operation in SHORTCUTS.items():
            text = (SRC_DIR / name).read_text(encoding="utf-8")
            self.assertIn(
                'call "%~dp0zmcpz-harness.cmd" ' + operation,
                text,
                name + " 必须转发到 zmcpz-harness.cmd 并带上对应操作",
            )

    def test_scripts_directory_stays_flat_import(self) -> None:
        self.assertFalse(
            (SCRIPTS_DIR / "__init__.py").exists(),
            "scripts 为 flat-import 目录，不得建 __init__.py",
        )


class EntryScriptTests(unittest.TestCase):
    """入口运行时定位：优先 .venv，系统解释器交给 bootstrap，不读 runtime.local.json。"""

    MAIN_ENTRIES = ("zmcpz-harness", "zmcpz-harness.cmd", "zmcpz-harness.ps1")

    def test_scripts_target_venv_without_runtime_local(self) -> None:
        for name in ENTRY_FILES:
            text = (SRC_DIR / name).read_text(encoding="utf-8")
            self.assertNotIn(
                "runtime.local.json", text, name + " 不得再读取 runtime.local.json"
            )
        for name in self.MAIN_ENTRIES:
            text = (SRC_DIR / name).read_text(encoding="utf-8")
            self.assertIn(".venv", text, name + " 必须定位 .venv 解释器")
            self.assertIn("bootstrap.py", text, name + " 必须由 bootstrap 接管系统解释器")
        sh_text = (SRC_DIR / "zmcpz-harness").read_text(encoding="utf-8")
        self.assertIn(".venv/bin/python", sh_text)
        for name in ("zmcpz-harness.cmd", "zmcpz-harness.ps1"):
            text = (SRC_DIR / name).read_text(encoding="utf-8")
            self.assertIn(".venv\\Scripts\\python.exe", text)

    def test_probe_imports_third_party_dependencies(self) -> None:
        # 半坏 venv（有解释器但缺 yaml/jsonschema）必须落到 bootstrap 分支；
        # 系统解释器只做引导，其探测仍只校验版本（否则首装必然失败）。
        runtime_vars = {
            "zmcpz-harness": "RUNTIME_PROBE",
            "zmcpz-harness.cmd": "RUNTIME_PROBE",
            "zmcpz-harness.ps1": "runtimeProbe",
        }
        venv_checks = {
            "zmcpz-harness": '"$RUNTIME_PROBE"',
            "zmcpz-harness.cmd": '"%RUNTIME_PROBE%"',
            "zmcpz-harness.ps1": "-Code $runtimeProbe",
        }
        for name, token in runtime_vars.items():
            text = (SRC_DIR / name).read_text(encoding="utf-8")
            self.assertIn(
                "yaml, jsonschema", text, name + " 运行期探测必须导入第三方依赖"
            )
            self.assertIn("import sys; raise SystemExit", text)
            self.assertIn(token, text, name + " 必须声明运行期探测变量")
            self.assertIn(
                venv_checks[name],
                text,
                name + " 的 .venv 探测必须使用运行期探测（含第三方依赖）",
            )


if __name__ == "__main__":
    unittest.main()
