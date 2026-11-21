"""config link 用例：按声明 id 写入个人本机路径，非 TTY 不静默、路径先校验后写。

覆盖 plan §功能C 的 ``config link``：``--force`` 补齐、TTY 询问、非 TTY 跳过、
``--dry-run`` 不落盘、目录/入口缺失时跳过，以及命令层经 harness 分派的输出。
基地路径一律经 ``ZMCPZ_HARNESS_HOME`` 注入临时目录，绝不写真实主目录。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import _bootstrap  # noqa: F401  路径注入（scripts）

from common import Blocked

try:
    import configuration
    import jsonschema  # noqa: F401  仅探测依赖可用性
    import yaml
except ImportError:  # jsonschema 依赖链含编译扩展，ABI 不匹配时整体跳过
    configuration = None  # type: ignore[assignment]
    yaml = None  # type: ignore[assignment]

VENDOR_READY = configuration is not None and yaml is not None
SKIP_REASON = "配置校验依赖 .venv 中的 jsonschema/PyYAML，请在项目 .venv 下运行本文件"

SRC_DIR = Path(__file__).resolve().parents[1]
HARNESS_PY = SRC_DIR / "scripts" / "harness.py"
HOME_ENV = "ZMCPZ_HARNESS_HOME"

CONFIG_TEXT = """
version: 1
knowledgeSources:
  - id: project-kb
    repository: git@example.com:team/project-kb.git
    entry: INDEX.md
    version: 2
"""

CONFIG_WITH_PATH = """
version: 1
knowledgeSources:
  - id: project-kb
    repository: git@example.com:team/project-kb.git
    entry: INDEX.md
    version: 2
    localPath: ../kb
"""


@unittest.skipUnless(VENDOR_READY, SKIP_REASON)
class ConfigLinkTests(unittest.TestCase):
    """link：写入、保留、跳过与 dry-run 的逐条状态。"""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.workspace = Path(self._temp.name)
        self.project = self.workspace / configuration.PROJECT_DIR_NAME
        self.project.mkdir()
        self.kb = self.workspace / "kb"
        self.kb.mkdir()
        (self.kb / "INDEX.md").write_text("# 索引\n", encoding="utf-8")

    def write_config(self, text: str = CONFIG_TEXT) -> Path:
        """在项目配置目录写入 config.yaml。

        Args:
            text: YAML 文本（自动去掉公共缩进）。

        Returns:
            写入的文件路径。
        """
        path = self.project / configuration.CONFIG_NAME
        path.write_text(text.lstrip(), encoding="utf-8")
        return path

    def local_document(self) -> dict[str, Any]:
        """读取已写入的 config.local.yaml。

        Returns:
            解析后的字典内容。
        """
        path = self.project / configuration.LOCAL_NAME
        return yaml.safe_load(path.read_text(encoding="utf-8")) or {}

    def test_non_tty_skips_without_force_and_force_writes_local_yaml(self) -> None:
        self.write_config(CONFIG_WITH_PATH)
        local_file = self.project / configuration.LOCAL_NAME

        skipped = configuration.link(self.workspace, interactive=False)

        self.assertFalse(skipped["written"], "非 TTY 且未 --force 时不得写文件")
        self.assertFalse(local_file.exists(), "非 TTY 未经 --force 不得生成 config.local.yaml")
        self.assertEqual([item["status"] for item in skipped["sources"]], ["skipped"])
        self.assertEqual(skipped["sources"][0]["reason"], "missing_local_path")

        forced = configuration.link(self.workspace, force=True, interactive=False)

        self.assertTrue(forced["written"], "--force 应按声明的 localPath 补齐并写文件")
        self.assertTrue(local_file.is_file())
        self.assertEqual([item["status"] for item in forced["sources"]], ["written"])
        document = self.local_document()
        self.assertEqual(document["version"], 1, "个人配置版本与共享声明一致")
        self.assertEqual(
            Path(document["knowledgeSources"][0]["localPath"]),
            self.kb.resolve(),
            "--force 写入的必须是 config.yaml 声明的本机路径",
        )

        again = configuration.link(self.workspace, force=True, interactive=False)
        self.assertFalse(again["written"], "内容未变化时不得重复写文件")
        self.assertEqual([item["status"] for item in again["sources"]], ["kept"])

    def test_interactive_prompt_writes_absolute_local_path(self) -> None:
        self.write_config()

        with mock.patch("builtins.input", return_value=str(self.kb)):
            result = configuration.link(self.workspace, interactive=True)

        self.assertTrue(result["written"])
        self.assertEqual(result["sources"][0]["status"], "written")
        self.assertEqual(
            Path(result["sources"][0]["localPath"]), self.kb.resolve()
        )
        document = self.local_document()
        self.assertEqual(
            Path(document["knowledgeSources"][0]["localPath"]), self.kb.resolve()
        )

        with mock.patch("builtins.input", return_value=""):
            kept = configuration.link(self.workspace, interactive=True)

        self.assertFalse(kept["written"], "空输入只跳过本条，不得抹掉已写入的路径")
        self.assertEqual(kept["sources"][0]["status"], "kept")

    def test_unreachable_directory_is_skipped(self) -> None:
        self.write_config()

        with mock.patch(
            "builtins.input", return_value=str(self.workspace / "absent")
        ):
            result = configuration.link(self.workspace, interactive=True)

        self.assertFalse(result["written"])
        self.assertEqual(result["sources"][0]["status"], "skipped")
        self.assertEqual(result["sources"][0]["reason"], "missing_source_path")
        self.assertFalse((self.project / configuration.LOCAL_NAME).exists())

    def test_missing_entry_file_is_skipped(self) -> None:
        self.write_config()
        empty = self.workspace / "empty-kb"
        empty.mkdir()

        with mock.patch("builtins.input", return_value=str(empty)):
            result = configuration.link(self.workspace, interactive=True)

        self.assertEqual(result["sources"][0]["status"], "skipped")
        self.assertEqual(result["sources"][0]["reason"], "missing_entry")
        self.assertFalse((self.project / configuration.LOCAL_NAME).exists())

    def test_dry_run_plans_without_writing(self) -> None:
        self.write_config(CONFIG_WITH_PATH)

        result = configuration.link(
            self.workspace, force=True, dry_run=True, interactive=False
        )

        self.assertTrue(result["dryRun"])
        self.assertFalse(result["written"])
        self.assertEqual(result["sources"][0]["status"], "written")
        self.assertFalse(
            (self.project / configuration.LOCAL_NAME).exists(),
            "dry-run 不得落盘",
        )

    def test_undeclared_local_entries_are_preserved(self) -> None:
        self.write_config(CONFIG_WITH_PATH)
        local_file = self.project / configuration.LOCAL_NAME
        local_file.write_text(
            "# 我的手写注释\n"
            "version: 1\n"
            "knowledgeSources:\n"
            "  - id: legacy-kb\n"
            "    localPath: " + str(self.kb) + "\n",
            encoding="utf-8",
        )

        planned = configuration.link(self.workspace, interactive=False)

        self.assertFalse(planned["written"], "非 TTY 未 --force 时不得写文件")
        planned_status = {
            item["id"]: (item["status"], item.get("reason"))
            for item in planned["sources"]
        }
        self.assertEqual(
            planned_status["legacy-kb"],
            ("kept", "undeclared_id"),
            "config.yaml 未声明的存量条目必须在摘要中明示保留",
        )

        forced = configuration.link(self.workspace, force=True, interactive=False)

        self.assertTrue(forced["written"])
        document = self.local_document()
        self.assertEqual(
            [item["id"] for item in document["knowledgeSources"]],
            ["project-kb", "legacy-kb"],
            "未声明的存量条目必须原样保留，不得静默裁掉个人配置",
        )
        kept = {
            item["id"]: item.get("reason")
            for item in forced["sources"]
            if item["status"] == "kept"
        }
        self.assertEqual(kept.get("legacy-kb"), "undeclared_id")

    def test_missing_config_blocks(self) -> None:
        with self.assertRaises(Blocked) as context:
            configuration.link(self.workspace, interactive=False)
        self.assertIn("missing_config", str(context.exception))


@unittest.skipUnless(VENDOR_READY, SKIP_REASON)
class ConfigLinkCliTests(unittest.TestCase):
    """命令层：config link 经 harness 分派后输出 JSON 与退出码。"""

    def setUp(self) -> None:
        self._temp = tempfile.TemporaryDirectory()
        self.addCleanup(self._temp.cleanup)
        self.root = Path(self._temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.home = self.root / "home"
        self.home.mkdir()
        self.project = self.workspace / configuration.PROJECT_DIR_NAME
        self.project.mkdir()
        self.kb = self.workspace / "kb"
        self.kb.mkdir()
        (self.kb / "INDEX.md").write_text("# 索引\n", encoding="utf-8")
        (self.project / configuration.CONFIG_NAME).write_text(
            CONFIG_WITH_PATH.lstrip(), encoding="utf-8"
        )

    def run_cli(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        """运行 harness 子进程，注入临时用户级根。

        Args:
            arguments: 传给 ``config`` 子命令的参数。

        Returns:
            完成结果（stdout 为单行 JSON）。
        """
        env = dict(os.environ)
        env[HOME_ENV] = str(self.home)
        return subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(HARNESS_PY),
                "config",
                *arguments,
                "--workspace",
                str(self.workspace),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
        )

    def test_link_without_force_reports_not_written(self) -> None:
        completed = self.run_cli("link")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["operation"], "config")
        self.assertFalse(payload["data"]["written"], "非 TTY 必须显式报告未写入")
        self.assertEqual(payload["data"]["sources"][0]["status"], "skipped")

    def test_link_with_force_writes_local_yaml(self) -> None:
        completed = self.run_cli("link", "--force")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertTrue(payload["data"]["written"])
        self.assertTrue((self.project / configuration.LOCAL_NAME).is_file())

    def test_resolve_still_works_after_link(self) -> None:
        self.assertEqual(self.run_cli("link", "--force").returncode, 0)

        completed = self.run_cli("resolve")

        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(len(payload["data"]["configDigest"]), 64)


if __name__ == "__main__":
    unittest.main()
