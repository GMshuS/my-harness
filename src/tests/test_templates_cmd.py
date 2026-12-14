"""templates 子命令用例：test 预留为空、来源优先级、命中路径与协议输出。

项目级 schema.yaml 在临时工作区内构造，绝不触碰真实项目配置；模板库复用发布包真实数据。
"""

from __future__ import annotations

import json
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401  路径注入（scripts）
import templates_cmd
from common import Blocked

SRC_DIR = Path(__file__).resolve().parents[1]
HARNESS_PY = SRC_DIR / "scripts" / "harness.py"


def schema_text(dev: str | None) -> str:
    """构造最小 schema.yaml 文本。

    Args:
        dev: dev 模板值；None 写 null。

    Returns:
        schema.yaml 文本。
    """
    value = "null" if dev is None else '"' + dev + '"'
    return "version: 1\ntemplates:\n  prd: null\n  dev: " + value + "\n  test: null\n"


class TemplatesCommandTests(unittest.TestCase):
    """查询口径：test 预留、global 唯一候选、project 覆盖与命中路径。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.package = self.root / "package"
        shutil.copytree(SRC_DIR / "templates", self.package / "templates")

    def tearDown(self) -> None:
        self.temp.cleanup()

    def write_schema(self, dev: str | None) -> Path:
        """写入项目级 schema.yaml。

        Args:
            dev: dev 模板值。

        Returns:
            schema.yaml 路径。
        """
        project = self.workspace / templates_cmd.PROJECT_DIR_NAME
        project.mkdir(parents=True, exist_ok=True)
        target = project / templates_cmd.SCHEMA_TARGET
        target.write_text(schema_text(dev), encoding="utf-8")
        return target

    def test_kind_test_returns_reserved_empty(self) -> None:
        result = templates_cmd.query("test", self.workspace, self.package)

        self.assertTrue(result["reserved"])
        self.assertIsNone(result["effective"])
        self.assertEqual(result["candidates"], [])
        self.assertEqual(result["source"], templates_cmd.SOURCE_NONE)
        self.assertFalse(
            (self.workspace / templates_cmd.PROJECT_DIR_NAME / "schema.yaml").exists()
        )

    def test_kind_prd_uses_global_unique_candidate(self) -> None:
        result = templates_cmd.query("prd", self.workspace, self.package)
        self.assertEqual(result["effective"], "prd-standard@1.0")
        self.assertEqual(result["source"], templates_cmd.SOURCE_GLOBAL)
        self.assertTrue(result["unique"])
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["effectivePath"], result["candidates"][0]["path"])
        self.assertTrue(Path(result["effectivePath"]).is_file())
        self.assertEqual(result["warnings"], [])

    def test_kind_dev_uses_global_unique_candidate(self) -> None:
        result = templates_cmd.query("dev", self.workspace, self.package)
        self.assertEqual(result["effective"], "dev-standard@1.0")
        self.assertEqual(result["source"], templates_cmd.SOURCE_GLOBAL)
        self.assertTrue(result["unique"])
        self.assertEqual(len(result["candidates"]), 1)
        self.assertEqual(result["effectivePath"], result["candidates"][0]["path"])
        self.assertTrue(Path(result["effectivePath"]).is_file())
        self.assertEqual(result["warnings"], [])

    def test_project_value_overrides_global(self) -> None:
        self.write_schema("dev-standard@1.0")
        result = templates_cmd.query("dev", self.workspace, self.package)
        self.assertEqual(result["effective"], "dev-standard@1.0")
        self.assertEqual(result["source"], templates_cmd.SOURCE_PROJECT)

    def test_effective_path_resolves_project_template(self) -> None:
        self.write_schema("dev-standard@1.0")

        result = templates_cmd.query("dev", self.workspace, self.package)

        expected = Path(self.package) / "templates" / "dev" / "dev-standard.md"
        self.assertEqual(result["effective"], "dev-standard@1.0")
        self.assertEqual(result["effectivePath"], str(expected))
        self.assertTrue(Path(result["effectivePath"]).is_file())
        self.assertEqual(result["warnings"], [])

    def test_unresolved_project_template_reports_warning(self) -> None:
        self.write_schema("absent@9.9")

        result = templates_cmd.query("dev", self.workspace, self.package)

        self.assertIsNone(result["effectivePath"])
        self.assertEqual(len(result["warnings"]), 1)
        self.assertIn("template_path_unresolved", result["warnings"][0])

    def test_unknown_kind_is_blocked(self) -> None:
        with self.assertRaises(Blocked) as blocked:
            templates_cmd.query("unknown", self.workspace, self.package)
        self.assertTrue(str(blocked.exception).startswith("unknown_template_kind"))

    def test_invalid_project_value_is_blocked(self) -> None:
        schema = self.write_schema(None)
        schema.write_text(
            schema_text(None).replace("dev: null", "dev: 123"), encoding="utf-8"
        )
        with self.assertRaises(Blocked) as blocked:
            templates_cmd.query("dev", self.workspace, self.package)
        self.assertTrue(str(blocked.exception).startswith("invalid_project_template"))

    def test_templates_subcommand_returns_protocol_json(self) -> None:
        completed = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(HARNESS_PY),
                "templates",
                "--kind",
                "test",
                "--workspace",
                str(self.workspace),
                "--package",
                str(self.package),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["operation"], "templates")
        self.assertTrue(payload["data"]["reserved"])


class FlowStateTests(unittest.TestCase):
    """flow-state 模块已删除：确认模板解析不再落盘流程锁定文件。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.package = self.root / "package"
        shutil.copytree(SRC_DIR / "templates", self.package / "templates")
        self.project = self.workspace / templates_cmd.PROJECT_DIR_NAME
        self.project.mkdir()
        (self.project / templates_cmd.SCHEMA_TARGET).write_text(
            schema_text("dev-standard@1.0"), encoding="utf-8"
        )

    def test_flow_state_module_is_removed(self) -> None:
        with self.assertRaises(ImportError):
            import flow_state  # noqa: F401  已随 E-2 删除

    def test_templates_query_does_not_write_flow_state(self) -> None:
        templates_cmd.query("dev", self.workspace, self.package)

        self.assertEqual(
            sorted(path.name for path in self.project.iterdir()),
            [templates_cmd.SCHEMA_TARGET],
            "templates 命令只读，不得写 *-flow-state.json",
        )


if __name__ == "__main__":
    unittest.main()
