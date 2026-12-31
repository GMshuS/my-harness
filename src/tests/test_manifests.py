"""adapter manifest 用例：四工具格式声明、字段映射与降级策略的结构校验。"""

from __future__ import annotations

import unittest
from pathlib import Path
from typing import Any

import _bootstrap  # noqa: F401  路径注入（scripts）

import yaml

SRC_DIR = Path(__file__).resolve().parents[1]
ADAPTERS_DIR = SRC_DIR / "adapters"
HEADER_SPEC_PATH = SRC_DIR / "agents" / "header-spec.yaml"
MANIFEST_PATHS = sorted(ADAPTERS_DIR.glob("*/manifest.yaml"))
EXPECTED_TOOLS = {"opencode", "codebuddy", "claude-code", "codex"}
SEMANTIC_FIELDS = {"name", "description", "mode", "temperature", "tools", "permission"}
DOWNGRADE_KEYS = {"temperature", "mode", "permission", "tools"}
OPTIONAL_DOWNGRADE_KEYS = {"name"}
TOOL_STYLES = {"booleans", "csv", "list", "omit"}
FORMAT_EXTENSIONS = {"md": ".md", "toml": ".toml"}
CAPABILITIES = {"native", "mapped", "omit"}


def load_manifest(path: Path) -> dict[str, Any]:
    """读取并解析一份 adapter manifest。

    Args:
        path: manifest 文件路径。

    Returns:
        manifest 的字典结构。
    """
    return yaml.safe_load(path.read_text(encoding="utf-8"))


class ManifestStructureTests(unittest.TestCase):
    """四份 manifest 的共有契约。"""

    def setUp(self) -> None:
        self.manifests = {
            path.parent.name: load_manifest(path) for path in MANIFEST_PATHS
        }
        self.header_spec = yaml.safe_load(HEADER_SPEC_PATH.read_text(encoding="utf-8"))

    def test_four_manifests_exist(self) -> None:
        self.assertEqual(set(self.manifests), EXPECTED_TOOLS)

    def test_each_manifest_declares_format_discovery_and_field_map(self) -> None:
        for tool, manifest in self.manifests.items():
            self.assertEqual(manifest["schema"], "adapter-manifest/v1", tool)
            self.assertIn(manifest["format"], FORMAT_EXTENSIONS, tool)
            discovery = manifest["discovery"]
            self.assertTrue(
                discovery["user"].startswith("~"),
                tool + " 的 user 发现目录需以用户主目录为锚",
            )
            self.assertTrue(discovery["project"], tool + " 必须登记 project 发现目录（本期不落地）")
            self.assertTrue(manifest["field_map"], tool + " 的 field_map 不能为空")
            self.assertIn("fixed", manifest, tool + " 必须声明 fixed（可为空）")

    def test_manifest_tool_matches_directory_name(self) -> None:
        for tool, manifest in self.manifests.items():
            self.assertEqual(manifest["tool"], tool, "manifest 的 tool 必须与目录名一致")

    def test_skill_discovery_mode_is_valid(self) -> None:
        modes = {"canonical", "link"}
        for tool, manifest in self.manifests.items():
            skill = manifest["skill_discovery"]
            self.assertTrue(skill["supported"], tool + " 本版应全部支持 skill")
            self.assertIn(skill.get("mode", "link"), modes, tool)
        self.assertEqual(self.manifests["codex"]["skill_discovery"]["mode"], "canonical")

    def test_format_and_extension_agree(self) -> None:
        for tool, manifest in self.manifests.items():
            expected = FORMAT_EXTENSIONS[manifest["format"]]
            self.assertEqual(
                manifest["extension"], expected, tool + " 的 extension 与 format 不一致"
            )

    def test_toml_manifest_declares_body_field(self) -> None:
        for tool, manifest in self.manifests.items():
            if manifest["format"] == "toml":
                self.assertEqual(
                    manifest.get("body_field"),
                    "developer_instructions",
                    tool + " 的正文字段名",
                )
            else:
                self.assertNotIn(
                    "body_field", manifest, tool + " 为 Markdown，不需要 body_field"
                )

    def test_field_map_keys_are_semantic_fields(self) -> None:
        for tool, manifest in self.manifests.items():
            unknown = set(manifest["field_map"]) - SEMANTIC_FIELDS
            self.assertEqual(
                unknown, set(), tool + " 的 field_map 含未知语义键： " + str(unknown)
            )

    def test_every_semantic_field_is_mapped_or_downgraded(self) -> None:
        for tool, manifest in self.manifests.items():
            covered = set(manifest["field_map"]) | set(manifest["downgrade"])
            missing = SEMANTIC_FIELDS - covered
            self.assertEqual(missing, set(), tool + " 未处理语义字段： " + str(missing))

    def test_downgrade_covers_temperature_mode_permission_and_tools(self) -> None:
        for tool, manifest in self.manifests.items():
            declared = set(manifest["downgrade"])
            self.assertEqual(
                declared - OPTIONAL_DOWNGRADE_KEYS,
                DOWNGRADE_KEYS,
                tool + " 的降级策略必须覆盖四类字段（name 可选）",
            )
            self.assertEqual(
                declared - DOWNGRADE_KEYS - OPTIONAL_DOWNGRADE_KEYS,
                set(),
                tool + " 声明了未登记的降级项",
            )
            for field, policy in manifest["downgrade"].items():
                self.assertTrue(policy["strategy"], tool + "." + field + " 缺少 strategy")
                if policy["strategy"] == "omit":
                    self.assertTrue(
                        policy.get("reason"), tool + "." + field + " 省略时必须给出原因"
                    )

    def test_capability_levels_are_declared(self) -> None:
        for tool, manifest in self.manifests.items():
            capability = manifest["capability"]
            self.assertEqual(
                set(capability), {"mode", "temperature", "permission", "tools"}, tool
            )
            for field, level in capability.items():
                self.assertIn(level, CAPABILITIES, tool + "." + field + " 的支持等级非法")

    def test_notes_record_verification_status(self) -> None:
        for tool, manifest in self.manifests.items():
            notes = manifest["notes"]
            self.assertIsInstance(notes["verified"], bool, tool + " 必须标注是否已实测")
            self.assertTrue(notes["sources"], tool + " 必须给出官方源")
            for source in notes["sources"]:
                self.assertTrue(str(source).startswith("http"), tool + " 的来源必须是链接")
            self.assertTrue(notes["pending"], tool + " 必须列出待实测项")


class ManifestMappingTests(unittest.TestCase):
    """manifest 与 header-spec 的跨文件一致性。"""

    def setUp(self) -> None:
        self.manifests = {
            path.parent.name: load_manifest(path) for path in MANIFEST_PATHS
        }
        self.header_spec = yaml.safe_load(HEADER_SPEC_PATH.read_text(encoding="utf-8"))
        self.vocabulary = set(self.header_spec["tools_vocabulary"])
        self.levels = set(self.header_spec["permission_levels"])

    def test_tool_names_cover_header_spec_vocabulary(self) -> None:
        for tool, manifest in self.manifests.items():
            tools = manifest["tools"]
            self.assertIn(tools["style"], TOOL_STYLES, tool + " 的工具声明形式非法")
            if tools["style"] == "omit":
                continue
            self.assertEqual(set(tools["names"]), self.vocabulary, tool + " 的工具名映射键不完整")

    def test_permission_level_map_covers_all_levels(self) -> None:
        for tool, manifest in self.manifests.items():
            policy = manifest["downgrade"]["permission"]
            if policy["strategy"] != "map":
                continue
            self.assertEqual(
                set(policy["level_map"]), self.levels, tool + " 的权限级别映射必须覆盖全部语义级别"
            )

    def test_band_policies_declare_ordered_bands(self) -> None:
        for tool, manifest in self.manifests.items():
            for field in ("temperature",):
                policy = manifest["downgrade"][field]
                if policy["strategy"] != "band":
                    continue
                bands = policy["bands"]
                self.assertTrue(bands, tool + "." + field + " 的档位不能为空")
                maxima = [band["max"] for band in bands]
                self.assertEqual(
                    maxima, sorted(maxima), tool + "." + field + " 的档位必须按升序"
                )
                self.assertGreaterEqual(
                    maxima[-1], 1.0, tool + "." + field + " 的档位必须覆盖 1.0"
                )

    def test_opencode_v2_omits_name_temperature_and_tools(self) -> None:
        opencode = self.manifests["opencode"]
        self.assertNotIn("name", opencode["field_map"], "V2 由文件路径推导 agent ID")
        self.assertNotIn("temperature", opencode["field_map"])
        self.assertNotIn("tools", opencode["field_map"])
        for field in ("name", "temperature", "tools"):
            self.assertEqual(
                opencode["downgrade"][field]["strategy"],
                "omit",
                "opencode." + field + " 必须声明省略策略",
            )
        self.assertEqual(
            opencode["tools"]["style"],
            "omit",
            "OpenCode V2 工具访问由 permissions 表达",
        )

    def test_only_non_opencode_tools_use_boolean_tool_style(self) -> None:
        for tool, manifest in self.manifests.items():
            style = manifest["tools"]["style"]
            if tool == "opencode":
                self.assertEqual(style, "omit", "OpenCode V2 不写 tools 字段")
            else:
                self.assertNotEqual(style, "booleans", tool + " 不使用布尔工具开关形式")

    def test_codebuddy_declares_manual_plugin_bundle(self) -> None:
        codebuddy = self.manifests["codebuddy"]
        manual = codebuddy["manual_agents"]
        self.assertEqual(manual["modes"], ["primary"])
        self.assertEqual(manual["user"], "~/.codebuddy/manual-agents/plugins")
        self.assertEqual(manual["roleFlag"], "dualRegister")
        self.assertNotIn("subagentMode", manual)
        self.assertEqual(codebuddy["fixed"], {})
        marketplace = manual["marketplace"]
        self.assertEqual(marketplace["manifest_file"], "marketplace.json")
        self.assertEqual(marketplace["manifest_dir"], ".codebuddy-plugin")
        self.assertEqual(marketplace["name"], "manual-agents")
        self.assertEqual(marketplace["source_prefix"], "./plugins/")
        cache = manual["plugin_cache"]
        self.assertEqual(cache["cache_dir"], "~/.codebuddy/plugins/cache")
        self.assertEqual(
            cache["registry_file"], "~/.codebuddy/plugins/installed_plugins.json"
        )
        self.assertEqual(cache["registry_key_format"], "{plugin}@{marketplace}")
        self.assertEqual(codebuddy["tools"]["names"]["read"], ["Read", "Glob", "Grep"])
        self.assertEqual(codebuddy["tools"]["names"]["skill"], ["Skill"])
        self.assertEqual(
            codebuddy["downgrade"]["mode"]["map"]["primary"],
            "manual",
            "未标记 dualRegister 的 primary 角色保持原有字段值",
        )
        self.assertEqual(
            codebuddy["tools"]["names"]["task"],
            "Agent",
            "调度角色的 task 能力必须映射为当前工具名 Agent",
        )
        self.assertEqual(codebuddy["field_map"]["mode"], "agentMode")
        dual = [
            name
            for name, role in self.header_spec["agents"].items()
            if role.get("dualRegister") is True
        ]
        primary = [
            name
            for name, role in self.header_spec["agents"].items()
            if role.get("mode") == "primary"
        ]
        self.assertEqual(
            dual, primary, "所有 primary 角色都必须声明 dualRegister: true"
        )


class OpenCodeV2Tests(unittest.TestCase):
    """OpenCode V2：发现目录、字段映射与 permissions 规则表。"""

    def setUp(self) -> None:
        self.manifest = load_manifest(ADAPTERS_DIR / "opencode" / "manifest.yaml")
        self.header_spec = yaml.safe_load(HEADER_SPEC_PATH.read_text(encoding="utf-8"))

    def test_v2_discovery_and_permissions_rules(self) -> None:
        self.assertEqual(
            self.manifest["discovery"]["user"],
            "~/.config/opencode/agents",
            "V2 user 级发现目录必须切到 ~/.config/opencode/agents",
        )
        self.assertEqual(
            set(self.manifest["field_map"]),
            {"description", "mode", "permission"},
            "V2 只保留 description / mode / permission 三个语义字段",
        )
        self.assertEqual(self.manifest["field_map"]["permission"], "permissions")
        policy = self.manifest["downgrade"]["permission"]
        self.assertEqual(policy["strategy"], "rules")
        self.assertEqual(
            set(policy["level_map"]),
            set(self.header_spec["permission_levels"]),
            "rules 策略的通配回退必须覆盖全部语义权限级别",
        )

        import adapters  # 延迟导入：map_role 复用同一份数据

        result = adapters.map_role(
            self.manifest, adapters.role_of(self.header_spec, "dev-flow-code")
        )

        self.assertNotIn("name", result["fields"], "V2 成品不得写 name")
        self.assertNotIn("temperature", result["fields"])
        self.assertNotIn("tools", result["fields"])
        self.assertEqual(
            result["fields"]["permissions"],
            [
                {"action": "edit", "resource": "*", "effect": "allow"},
                {"action": "shell", "resource": "*", "effect": "allow"},
            ],
            "路径规则按声明顺序展开，bash 映射为 shell",
        )
        reported = {item["field"] for item in result["downgrades"]}
        self.assertEqual(
            reported,
            {"name", "temperature", "tools"},
            "省略 name / temperature / tools 必须逐项回报",
        )

    def test_v2_project_discovery_is_registered(self) -> None:
        self.assertEqual(
            self.manifest["discovery"]["project"],
            ".opencode/agents",
            "project 级发现目录仅登记，保持相对路径",
        )


if __name__ == "__main__":
    unittest.main()
