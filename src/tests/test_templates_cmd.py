"""templates 子命令用例：test 预留为空、来源优先级与协议输出。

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
import flow_state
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
    """查询口径：test 预留、global 唯一候选、project 与 flow 覆盖。"""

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

    def test_kind_dev_with_multiple_candidates_is_not_unique(self) -> None:
        result = templates_cmd.query("dev", self.workspace, self.package)
        self.assertFalse(result["unique"])
        self.assertIsNone(result["effective"])
        self.assertEqual(result["source"], templates_cmd.SOURCE_NONE)
        self.assertEqual(len(result["candidates"]), 2)

    def test_project_value_overrides_global(self) -> None:
        self.write_schema("backend@2.0")
        result = templates_cmd.query("dev", self.workspace, self.package)
        self.assertEqual(result["effective"], "backend@2.0")
        self.assertEqual(result["source"], templates_cmd.SOURCE_PROJECT)

    def test_flow_choice_has_highest_priority(self) -> None:
        self.write_schema("backend@2.0")
        result = templates_cmd.query(
            "dev", self.workspace, self.package, flow_choice="backend@flow"
        )
        self.assertEqual(result["effective"], "backend@flow")
        self.assertEqual(result["source"], templates_cmd.SOURCE_FLOW)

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
    """flow-state 写一次、后续只读，且优先级高于项目级默认。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.package = self.root / "package"
        shutil.copytree(SRC_DIR / "templates", self.package / "templates")

    def test_flow_state_locks_once(self) -> None:
        first = flow_state.lock(self.workspace, "dev", "backend@1.0")
        second = flow_state.lock(self.workspace, "dev", "backend@2.0")

        self.assertEqual(first, "backend@1.0")
        self.assertEqual(second, "backend@1.0", "二次锁定不得改写首次选择")
        self.assertEqual(flow_state.read(self.workspace, "dev"), "backend@1.0")
        path = flow_state.state_path(self.workspace, "dev")
        self.assertEqual(path.name, "dev-flow-state.json")
        document = json.loads(path.read_text(encoding="utf-8"))
        self.assertEqual(document["schema"], flow_state.FLOW_STATE_SCHEMA)
        self.assertEqual(document["flow"], "dev")

    def test_unset_flow_state_reads_none(self) -> None:
        self.assertIsNone(flow_state.read(self.workspace, "prd"))

    def test_flow_state_path_accepts_doc_path(self) -> None:
        doc_path = self.root / "flow-doc"
        path = flow_state.state_path(self.workspace, "prd", doc_path=doc_path)
        self.assertEqual(path, doc_path.resolve() / "prd-flow-state.json")

    def test_unknown_flow_is_blocked(self) -> None:
        with self.assertRaises(Blocked) as blocked:
            flow_state.lock(self.workspace, "unknown", "x@1")
        self.assertTrue(str(blocked.exception).startswith("unknown_flow"))

    def test_empty_template_is_blocked(self) -> None:
        with self.assertRaises(Blocked) as blocked:
            flow_state.lock(self.workspace, "dev", "  ")
        self.assertTrue(str(blocked.exception).startswith("invalid_flow_template"))

    def test_damaged_flow_state_is_blocked(self) -> None:
        path = flow_state.state_path(self.workspace, "dev")
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text("{not json", encoding="utf-8")
        with self.assertRaises(Blocked) as blocked:
            flow_state.read(self.workspace, "dev")
        self.assertTrue(str(blocked.exception).startswith("damaged_flow_state"))

    def test_templates_query_prefers_locked_flow_state(self) -> None:
        flow_state.lock(self.workspace, "prd", "prd-custom@9.9")
        result = templates_cmd.query("prd", self.workspace, self.package)

        self.assertEqual(result["effective"], "prd-custom@9.9")
        self.assertEqual(result["source"], templates_cmd.SOURCE_FLOW)

    def test_explicit_flow_choice_beats_file(self) -> None:
        flow_state.lock(self.workspace, "prd", "prd-custom@9.9")
        result = templates_cmd.query(
            "prd", self.workspace, self.package, flow_choice="prd-cli@1.0"
        )
        self.assertEqual(result["effective"], "prd-cli@1.0")


if __name__ == "__main__":
    unittest.main()
