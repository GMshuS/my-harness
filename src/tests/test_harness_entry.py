"""入口体系与命令协议用例：入口三件套布局、component 协议、退出码与目录守卫。"""

from __future__ import annotations

import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401  路径注入（scripts + _vendor）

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
SHORTCUTS = {"install.cmd": "install", "update.cmd": "update", "uninstall.cmd": "uninstall"}
TEXT_SUFFIXES = {".py", ".md", ".yaml", ".yml", ".json", ".cmd", ".ps1", ".sh"}
SCANNED_DIRS = ("scripts", "tests", "adapters", "agents", "templates", "config", "docs")
# 分片拼接：本文件自身也不得出现历史实现目录写法，交付前全仓库检索该串应为空。
LEGACY_DIR_TOKEN = "l" + "ib/"
LEGACY_DIR_NAME = "l" + "ib"
SKIPPED_DIR_NAMES = {"_vendor", "__pycache__"}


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
        self.assertTrue(payload["reasonCodes"][0].startswith("unknown_operation"))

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
            (SCRIPTS_DIR / "__init__.py").exists(), "scripts 为 flat-import 目录，不得建 __init__.py"
        )


if __name__ == "__main__":
    unittest.main()
