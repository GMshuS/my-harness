"""adapter 映射用例：四工具的角色取值映射、能力降级回报与发现目录解析。

用例只用发布包自带的四份 manifest 与 header-spec（真实数据驱动），
断言降级结论，不复制 manifest 内容，避免数据与用例双维护。
"""

from __future__ import annotations

import copy
import unittest
from pathlib import Path
from typing import Any

import _bootstrap  # noqa: F401  路径注入（scripts）

import adapters
from common import Blocked

TOOLS = ("opencode", "codebuddy", "claude-code", "codex")


class AdapterMappingTests(unittest.TestCase):
    """map_role：语义取值 → 工具字段值。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.header_spec = adapters.load_header_spec()
        cls.manifests = {tool: adapters.load_manifest(tool) for tool in TOOLS}

    def map(self, tool: str, agent: str) -> dict[str, Any]:
        """用指定工具的 manifest 映射指定 agent 的角色取值。

        Args:
            tool: 工具名。
            agent: agent 名。

        Returns:
            ``{"fields": ..., "downgrades": ...}``。
        """
        return adapters.resolve_header(self.manifests[tool], self.header_spec, agent)

    def test_codebuddy_omits_temperature_and_reports_downgrade(self) -> None:
        result = self.map("codebuddy", "dev-flow-code")

        self.assertNotIn("temperature", result["fields"], "CodeBuddy 无温度字段，不得写入")
        self.assertNotIn("effort", result["fields"], "CodeBuddy 不用 effort 承载温度")
        omitted = [
            item for item in result["downgrades"] if item["field"] == "temperature"
        ]
        self.assertEqual(len(omitted), 1, "省略 temperature 必须回报一条降级记录")
        self.assertIsNone(omitted[0]["to"], "省略后的取值记为 None")
        self.assertTrue(omitted[0]["reason"], "省略必须写明原因")

    def test_opencode_v2_uses_description_mode_and_permissions_rules(self) -> None:
        result = self.map("opencode", "dev-flow-code")
        fields = result["fields"]

        self.assertNotIn("name", fields, "V2 agent ID 由文件路径推导，成品不写 name")
        self.assertEqual(fields["mode"], "subagent", "OpenCode 原生 mode 必须原样保留")
        self.assertNotIn("temperature", fields, "V2 无 temperature，用工具默认")
        self.assertNotIn("tools", fields, "V2 工具访问由 permissions 表达")
        self.assertEqual(
            fields["permissions"],
            [
                {"action": "edit", "resource": "*", "effect": "allow"},
                {"action": "shell", "resource": "*", "effect": "allow"},
            ],
            "路径级规则展开为 action/resource/effect 规则表",
        )
        self.assertEqual(
            {item["field"] for item in result["downgrades"]},
            {"name", "temperature", "tools"},
            "省略 name / temperature / tools 必须逐项回报",
        )

    def test_claude_code_maps_temperature_band_to_effort(self) -> None:
        low = self.map("claude-code", "dev-flow-code")["fields"]
        medium = self.map("claude-code", "dev-flow-code-review")["fields"]

        self.assertEqual(low["effort"], "low", "0.3 应落在 low 档")
        self.assertEqual(medium["effort"], "medium", "0.4 应落在 medium 档")
        self.assertNotIn("mode", low, "Claude Code 子代理无 mode 字段")
        self.assertNotIn("permission", low, "Claude Code 权限继承主会话，不写 agent 级权限")
        self.assertIn("Skill", low["tools"], "启用的语义工具需展开为本工具工具名")
        self.assertNotIn("Task", low["tools"], "未启用的语义工具不得出现")

    def test_codex_maps_permission_and_temperature_but_omits_tools(self) -> None:
        result = self.map("codex", "dev-flow-bugfix")
        fields = result["fields"]

        self.assertEqual(fields["model_reasoning_effort"], "low")
        self.assertEqual(fields["sandbox_mode"], "workspace-write")
        self.assertNotIn("tools", fields, "Codex 工具能力由 features.* 全局开关控制")
        self.assertNotIn("mode", fields, "Codex 子代理由 spawn 调起")
        omitted = [item for item in result["downgrades"] if item["field"] == "tools"]
        self.assertEqual(len(omitted), 1, "省略 tools 必须回报一条降级记录")

    def test_only_changed_values_are_reported(self) -> None:
        result = self.map("opencode", "dev-flow-code")
        reported = {item["field"] for item in result["downgrades"]}

        self.assertNotIn("mode", reported, "主/子语义与原值一致，不算降级")
        self.assertNotIn(
            "permission", reported, "路径规则按声明顺序展开，不算降级"
        )
        self.assertIn("name", reported, "V2 省略 name 必须回报")

    def test_field_order_follows_semantic_fields(self) -> None:
        for tool in TOOLS:
            with self.subTest(tool=tool):
                manifest = self.manifests[tool]
                expected = [
                    manifest["field_map"][field]
                    for field in adapters.SEMANTIC_FIELDS
                    if field in manifest["field_map"]
                    and manifest["downgrade"].get(field, {}).get("strategy") != "omit"
                ]
                fields = self.map(tool, "dev-flow-plan")["fields"]
                self.assertEqual(
                    list(fields),
                    expected,
                    "字段顺序必须与语义顺序一致，保证 frontmatter 哈希稳定",
                )

    def test_fixed_fields_are_not_part_of_role_mapping(self) -> None:
        fields = self.map("codebuddy", "dev-flow-plan")["fields"]
        self.assertNotIn("enabled", fields, "工具级固定项不进角色映射结果")
        self.assertEqual(
            self.manifests["codebuddy"]["fixed"],
            {},
            "CodeBuddy 5.0 不再使用 enabled / enabledAutoRun",
        )

    def test_every_tool_maps_every_declared_agent(self) -> None:
        for tool in TOOLS:
            manifest = self.manifests[tool]
            for agent in adapters.declared_agents(self.header_spec):
                with self.subTest(tool=tool, agent=agent):
                    result = self.map(tool, agent)
                    if "name" in manifest["field_map"]:
                        self.assertIn(
                            "name", result["fields"], "声明了 name 的工具必须写入"
                        )
                    self.assertIn("description", result["fields"])
                    for item in result["downgrades"]:
                        self.assertTrue(item["reason"], "每条降级都必须带原因")

    def test_role_missing_semantic_field_blocks(self) -> None:
        role = copy.deepcopy(
            adapters.role_of(self.header_spec, "dev-flow-code")
        )
        role.pop("temperature")

        with self.assertRaises(Blocked) as context:
            adapters.map_role(self.manifests["opencode"], role)
        self.assertIn("adapter_missing_field", str(context.exception))

    def test_unknown_mode_value_blocks(self) -> None:
        role = copy.deepcopy(adapters.role_of(self.header_spec, "dev-flow-code"))
        role["mode"] = "primary-like"

        with self.assertRaises(Blocked) as context:
            adapters.map_role(self.manifests["codebuddy"], role)
        self.assertIn("adapter_missing_field", str(context.exception))

    def test_unknown_permission_level_blocks(self) -> None:
        role = copy.deepcopy(adapters.role_of(self.header_spec, "dev-flow-code"))
        role["permission"] = {"level": "all", "edit": {}, "bash": {}}

        with self.assertRaises(Blocked) as context:
            adapters.map_role(self.manifests["codex"], role)
        self.assertIn("adapter_missing_field", str(context.exception))

    def test_unknown_agent_blocks(self) -> None:
        with self.assertRaises(Blocked) as context:
            adapters.resolve_header(
                self.manifests["opencode"], self.header_spec, "dev-test"
            )
        self.assertIn("header_spec_missing_agent", str(context.exception))


class MapRoleTests(unittest.TestCase):
    """name 可省略与 permissions 规则表两项能力（OpenCode V2 的前置能力）。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.header_spec = adapters.load_header_spec()

    def v2_manifest(self, **permission_policy: Any) -> dict[str, Any]:
        """构造声明 name=omit 与 permission=rules 的 manifest。

        Args:
            **permission_policy: 覆盖 ``downgrade.permission`` 的字段。

        Returns:
            可直接传给 ``map_role`` 的 manifest。
        """
        manifest = copy.deepcopy(adapters.load_manifest("opencode"))
        manifest["field_map"].pop("name", None)
        manifest["downgrade"]["name"] = {
            "strategy": "omit",
            "reason": "agent ID 由文件路径推导",
        }
        policy: dict[str, Any] = {
            "strategy": "rules",
            "level_map": {
                "unrestricted": "allow",
                "workspace_write": "allow",
                "docs_only": "deny",
                "read_only": "deny",
            },
        }
        policy.update(permission_policy)
        manifest["downgrade"]["permission"] = policy
        return manifest

    def test_name_omit_and_permission_rules(self) -> None:
        manifest = self.v2_manifest()
        role = adapters.role_of(self.header_spec, "prd-flow")

        result = adapters.map_role(manifest, role)

        self.assertNotIn("name", result["fields"], "name=omit 时成品不得写 name")
        self.assertEqual(result["fields"]["description"], role["description"])
        self.assertIn(
            "name",
            [item["field"] for item in result["downgrades"]],
            "省略 name 必须回报降级记录",
        )
        rules = result["fields"]["permissions"]
        self.assertEqual(
            rules,
            [
                {"action": "edit", "resource": "*", "effect": "deny"},
                {"action": "edit", "resource": "**/clarify.md", "effect": "allow"},
                {"action": "edit", "resource": "**/prd.md", "effect": "allow"},
                {"action": "edit", "resource": "**/prd-review.md", "effect": "allow"},
                {
                    "action": "edit",
                    "resource": "**/prd-flow-state.json",
                    "effect": "allow",
                },
                {"action": "shell", "resource": "*", "effect": "allow"},
            ],
            "路径规则按声明顺序展开，bash 映射为 shell",
        )

    def test_permission_rules_fall_back_to_level_map_per_group(self) -> None:
        manifest = self.v2_manifest()
        role = copy.deepcopy(adapters.role_of(self.header_spec, "design-flow"))
        role["permission"] = {"level": "docs_only", "edit": {}, "bash": {}}

        result = adapters.map_role(manifest, role)

        self.assertEqual(
            result["fields"]["permissions"],
            [
                {"action": "edit", "resource": "*", "effect": "deny"},
                {"action": "shell", "resource": "*", "effect": "deny"},
            ],
            "两组都无路径规则时按动作分别回退 level_map 的通配规则",
        )
        self.assertIn(
            "permission",
            [item["field"] for item in result["downgrades"]],
            "通配回退必须回报降级记录",
        )

    def test_permission_rules_fallback_fills_only_missing_group(self) -> None:
        manifest = self.v2_manifest()
        role = copy.deepcopy(adapters.role_of(self.header_spec, "design-flow"))
        role["permission"] = {
            "level": "docs_only",
            "edit": {"**/design.md": "allow"},
            "bash": {},
        }

        result = adapters.map_role(manifest, role)

        self.assertEqual(
            result["fields"]["permissions"],
            [
                {"action": "edit", "resource": "**/design.md", "effect": "allow"},
                {"action": "shell", "resource": "*", "effect": "deny"},
            ],
            "已声明的一组保持路径规则，缺规则的一组单独回退，不得整组丢弃",
        )


class ManifestLoadingTests(unittest.TestCase):
    """load_manifest / validate_manifest：数据层错误的定位能力。"""

    def test_available_tools_lists_four_adapters(self) -> None:
        self.assertEqual(adapters.available_tools(), sorted(TOOLS))

    def test_missing_manifest_blocks(self) -> None:
        with self.assertRaises(Blocked) as context:
            adapters.load_manifest("absent")
        self.assertIn("adapter_missing_manifest", str(context.exception))

    def test_tool_name_with_path_separator_blocks(self) -> None:
        for name in ("../opencode", "..\\opencode", ""):
            with self.subTest(name=name):
                with self.assertRaises(Blocked) as context:
                    adapters.load_manifest(name)
                self.assertIn("invalid_tool_name", str(context.exception))

    def test_extension_must_match_format(self) -> None:
        manifest = adapters.load_manifest("opencode")
        manifest["extension"] = ".toml"
        with self.assertRaises(Blocked) as context:
            adapters.validate_manifest(manifest)
        self.assertIn("extension", str(context.exception))

    def test_unknown_strategy_blocks(self) -> None:
        manifest = adapters.load_manifest("codebuddy")
        manifest["downgrade"]["temperature"] = {"strategy": "guess"}
        with self.assertRaises(Blocked) as context:
            adapters.validate_manifest(manifest)
        self.assertIn("adapter_unknown_strategy", str(context.exception))

    def test_omitted_field_requires_reason(self) -> None:
        manifest = adapters.load_manifest("codex")
        manifest["downgrade"]["tools"] = {"strategy": "omit"}
        with self.assertRaises(Blocked) as context:
            adapters.validate_manifest(manifest)
        self.assertIn("reason", str(context.exception))

    def test_missing_required_key_blocks(self) -> None:
        manifest = adapters.load_manifest("claude-code")
        manifest.pop("capability")
        with self.assertRaises(Blocked) as context:
            adapters.validate_manifest(manifest)
        self.assertIn("adapter_missing_field", str(context.exception))

    def test_toml_manifest_requires_body_field(self) -> None:
        manifest = adapters.load_manifest("codex")
        manifest.pop("body_field")
        with self.assertRaises(Blocked) as context:
            adapters.validate_manifest(manifest)
        self.assertIn("body_field", str(context.exception))

    def test_header_spec_schema_is_checked(self) -> None:
        with self.assertRaises(Blocked) as context:
            adapters.load_header_spec(
                adapters.ADAPTERS_DIR / "opencode" / "manifest.yaml"
            )
        self.assertIn("invalid_header_spec", str(context.exception))


class DiscoveryTests(unittest.TestCase):
    """discovery_dir：发现目录解析（~ 展开与注入，绝不落到真实主目录）。"""

    def setUp(self) -> None:
        self.manifest = adapters.load_manifest("opencode")

    def test_user_discovery_expands_home(self) -> None:
        home = Path("C:/Users/harness-test")

        result = adapters.discovery_dir(self.manifest, "user", home=home)

        self.assertEqual(result, home / ".config" / "opencode" / "agents")
        self.assertTrue(str(result).startswith(str(home)), "必须落在注入的主目录内")

    def test_project_discovery_is_relative(self) -> None:
        self.assertEqual(
            adapters.discovery_dir(self.manifest, "project").as_posix(),
            ".opencode/agents",
            "project 级本期只登记，返回相对路径",
        )

    def test_undeclared_level_blocks(self) -> None:
        manifest = copy.deepcopy(self.manifest)
        manifest["discovery"].pop("project")
        with self.assertRaises(Blocked) as context:
            adapters.discovery_dir(manifest, "project")
        self.assertIn("discovery.project", str(context.exception))


if __name__ == "__main__":
    unittest.main()
