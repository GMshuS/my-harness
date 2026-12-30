"""header-spec 用例：9 个 agent 的角色字段完整性、取值域与工具词汇一致性。"""

from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any

import _bootstrap  # noqa: F401  路径注入（scripts）

import yaml

SRC_DIR = Path(__file__).resolve().parents[1]
HEADER_SPEC_PATH = SRC_DIR / "agents" / "header-spec.yaml"
EXPECTED_AGENTS = {
    "prd-flow",
    "design-flow",
    "dev-flow",
    "dev-flow-plan",
    "dev-flow-code",
    "dev-flow-code-review",
    "dev-flow-bugfix",
    "bugfix-flow",
    "archive-flow",
}
ROLE_FIELDS = ("name", "description", "mode", "temperature", "tools", "permission")
VALID_MODES = {"primary", "subagent"}


def load_header_spec() -> dict[str, Any]:
    """读取并解析 header-spec。

    Returns:
        header-spec 的字典结构。
    """
    return yaml.safe_load(HEADER_SPEC_PATH.read_text(encoding="utf-8"))


class HeaderSpecTests(unittest.TestCase):
    """角色取值层的结构约束。"""

    def setUp(self) -> None:
        self.spec = load_header_spec()
        self.agents: dict[str, dict[str, Any]] = self.spec["agents"]
        self.vocabulary: dict[str, str] = self.spec["tools_vocabulary"]
        self.levels: dict[str, str] = self.spec["permission_levels"]

    def test_all_eight_agents_declare_full_role_fields(self) -> None:
        self.assertEqual(set(self.agents), EXPECTED_AGENTS)
        for agent_name, role in self.agents.items():
            for field in ROLE_FIELDS:
                self.assertIn(field, role, agent_name + " 缺少角色字段： " + field)
            self.assertEqual(role["name"], agent_name, "name 必须与键一致： " + agent_name)

    def test_mode_is_primary_or_subagent(self) -> None:
        for agent_name, role in self.agents.items():
            self.assertIn(role["mode"], VALID_MODES, agent_name + " 的 mode 取值非法")

    def test_temperature_is_within_unit_interval(self) -> None:
        for agent_name, role in self.agents.items():
            value = role["temperature"]
            self.assertIsInstance(value, float, agent_name + " 的 temperature 必须是浮点数")
            self.assertGreaterEqual(value, 0.0, agent_name + " 的 temperature 越界")
            self.assertLessEqual(value, 1.0, agent_name + " 的 temperature 越界")

    def test_description_is_non_empty_chinese_text(self) -> None:
        for agent_name, role in self.agents.items():
            description = role["description"]
            self.assertIsInstance(
                description, str, agent_name + " 的 description 必须是字符串"
            )
            self.assertTrue(description.strip(), agent_name + " 的 description 不能为空")

    def test_tools_use_declared_vocabulary_only(self) -> None:
        for agent_name, role in self.agents.items():
            unknown = set(role["tools"]) - set(self.vocabulary)
            self.assertEqual(
                unknown, set(), agent_name + " 使用了未声明的工具键： " + str(unknown)
            )
            for key, enabled in role["tools"].items():
                self.assertIsInstance(enabled, bool, agent_name + "." + key + " 必须是布尔值")

    def test_permission_level_is_declared_in_vocabulary(self) -> None:
        for agent_name, role in self.agents.items():
            level = role["permission"]["level"]
            self.assertIn(
                level, self.levels, agent_name + " 的 permission.level 未在词汇表声明"
            )

    def test_permission_declares_path_rules(self) -> None:
        for agent_name, role in self.agents.items():
            permission = role["permission"]
            self.assertIn("edit", permission, agent_name + " 必须声明 edit 路径规则")
            self.assertIn("*", permission["edit"], agent_name + " 的 edit 规则必须含 * 兜底项")
            self.assertIn("bash", permission, agent_name + " 必须声明 bash 规则")

    def test_scaffolding_agents_keep_task_capability(self) -> None:
        for agent_name, role in self.agents.items():
            expected = agent_name == "dev-flow"
            self.assertEqual(
                role["tools"]["task"],
                expected,
                "只有调度型 dev-flow 可调起子代理： " + agent_name,
            )

    def test_header_spec_declares_schema_and_version(self) -> None:
        self.assertEqual(self.spec["schema"], "header-spec/v1")
        self.assertEqual(self.spec["version"], 1)


if __name__ == "__main__":
    unittest.main()
