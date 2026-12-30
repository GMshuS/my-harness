"""成品组装用例：MD frontmatter 稳定性、TOML 转义、发现目录写盘与幂等。

用例直接用发布包自带的四份 manifest 与 header-spec、以及真实 agent 正文驱动，
不复制数据文件内容，避免数据与用例双维护。
"""

from __future__ import annotations

import copy
import json
import tempfile
import tomllib
import unittest
from pathlib import Path
from typing import Any

import _bootstrap  # noqa: F401  路径注入（scripts）

import yaml

import adapters
import assemble
from common import Blocked

TOOLS = ("opencode", "codebuddy", "claude-code", "codex")
TOML_TOOLS = ("codex",)
MARKDOWN_TOOLS = ("opencode", "codebuddy", "claude-code")
AGENT = "dev-flow-code"
TRIPLE_QUOTES = '"' * 3
BODY = (
    "# 角色：测试正文\n"
    "\n"
    "含反斜杠 C:\\temp\\a.txt、三引号 " + TRIPLE_QUOTES + " 片段与制表符\t。\n"
)


class AssembleBaselineTests(unittest.TestCase):
    """成品结构基线：两种格式的骨架、字段顺序与模型字段禁令。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.header_spec = adapters.load_header_spec()
        cls.manifests = {tool: adapters.load_manifest(tool) for tool in TOOLS}

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def product(
        self, tool: str, agent: str = AGENT, body: str = BODY
    ) -> dict[str, Any]:
        """组装指定工具的单个成品（主目录注入临时目录，绝不写真实主目录）。

        Args:
            tool: 工具名。
            agent: agent 名。
            body: 正文全文。

        Returns:
            成品字典。
        """
        return assemble.assemble_agent(
            self.manifests[tool], self.header_spec, agent, body, self.home
        )

    def frontmatter(self, content: str) -> dict[str, Any]:
        """取出 Markdown 成品的 frontmatter 并解析。

        Args:
            content: 成品全文。

        Returns:
            解析后的 frontmatter 字典。
        """
        self.assertTrue(content.startswith("---\n"), "Markdown 成品必须以 frontmatter 开头")
        head = content[4:].partition("\n---\n")[0]
        return yaml.safe_load(head)

    def test_codex_output_escapes_triple_quotes(self) -> None:
        content = self.product("codex")["content"]

        self.assertEqual(
            content.count(TRIPLE_QUOTES),
            2,
            "正文中的三引号必须转义，成品中只保留起止两个分隔符",
        )
        parsed = tomllib.loads(content)
        body = parsed["developer_instructions"]
        self.assertIn(TRIPLE_QUOTES, body, "转义后再解析必须还原出原始三引号")
        self.assertIn("\\temp\\a.txt", body, "反斜杠必须还原为原始字符")
        self.assertTrue(body.startswith("# 角色：测试正文"), "正文首行不得被破坏")

    def test_codex_escapes_control_characters(self) -> None:
        content = self.product("codex", body="# x\n\n含响铃 \x07 字符的正文\n")["content"]

        self.assertNotIn("\x07", content, "控制字符必须转义为 \\uXXXX 形式")
        self.assertIn("\\u0007", content, "转义后应为 TOML 合法转义序列")
        parsed = tomllib.loads(content)
        self.assertIn("\x07", parsed["developer_instructions"], "解析后必须还原原始控制字符")

    def test_markdown_frontmatter_is_followed_by_body(self) -> None:
        content = self.product("opencode")["content"]

        fields = self.frontmatter(content)
        self.assertNotIn("name", fields, "OpenCode V2 由路径推导 agent ID")
        self.assertTrue(fields["description"], "description 必填")
        self.assertEqual(fields["mode"], "subagent", "mode 原样写入")
        body = content.partition("\n---\n")[2]
        self.assertTrue(body.startswith("\n# 角色：测试正文"), "frontmatter 与正文之间留一个空行")

    def test_markdown_field_order_follows_manifest_field_map(self) -> None:
        fields = self.frontmatter(self.product("claude-code")["content"])
        self.assertEqual(
            list(fields),
            ["name", "description", "tools", "effort"],
            "字段顺序必须按 manifest 的 field_map 声明顺序，保证哈希稳定",
        )

    def test_codebuddy_uses_5_0_tool_names_and_no_legacy_fixed_fields(self) -> None:
        fields = self.frontmatter(self.product("codebuddy")["content"])
        self.assertNotIn("enabled", fields)
        self.assertNotIn("enabledAutoRun", fields)
        self.assertEqual(
            fields["tools"],
            "Read,Glob,Grep,Write,Edit,Bash,Skill",
            "CodeBuddy 5.0 工具名与语义顺序必须来自 manifest",
        )

    def test_no_model_field_is_generated(self) -> None:
        for tool in MARKDOWN_TOOLS:
            with self.subTest(tool=tool):
                fields = self.frontmatter(self.product(tool)["content"])
                self.assertNotIn("model", fields, "模型一律不生成（各人用工具默认）")
        parsed = tomllib.loads(self.product("codex")["content"])
        self.assertNotIn("model", parsed, "TOML 成品同样不得生成 model")

    def test_codex_maps_temperature_to_effort_band(self) -> None:
        low = tomllib.loads(self.product("codex")["content"])
        medium = tomllib.loads(self.product("codex", "design-flow")["content"])

        self.assertEqual(
            low["model_reasoning_effort"], "low", "dev-flow-code 温度 0.3 落 low 档"
        )
        self.assertEqual(
            medium["model_reasoning_effort"], "medium", "design-flow 温度 0.5 落 medium 档"
        )
        self.assertEqual(low["sandbox_mode"], "workspace-write", "权限级别降级为 sandbox_mode")

    def test_name_is_optional_when_manifest_omits_it(self) -> None:
        manifest = copy.deepcopy(self.manifests["opencode"])

        product = assemble.assemble_agent(
            manifest, self.header_spec, AGENT, BODY, self.home
        )

        fields = self.frontmatter(product["content"])
        self.assertNotIn("name", fields, "field_map 未声明 name 时成品不得写 name")
        self.assertTrue(fields["description"], "description 仍是必填字段")

    def test_product_path_uses_discovery_user_directory(self) -> None:
        product = self.product("opencode")
        expected = adapters.discovery_dir(
            self.manifests["opencode"], "user", self.home
        ) / (AGENT + ".md")
        self.assertEqual(product["path"], expected, "落盘路径为发现目录/agent 名.扩展名")


class AssembleWriteTests(unittest.TestCase):
    """批量组装与写盘：覆盖全部声明 agent、dry-run 不落盘、幂等。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.header_spec = adapters.load_header_spec()
        cls.manifests = {tool: adapters.load_manifest(tool) for tool in TOOLS}

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_assemble_all_covers_declared_agents(self) -> None:
        products = assemble.assemble_all(
            self.manifests["opencode"], self.header_spec, home=self.home
        )

        self.assertEqual(
            [product["agent"] for product in products],
            adapters.declared_agents(self.header_spec),
            "成品顺序必须与 header-spec 声明顺序一致",
        )
        self.assertEqual(len(products), 9, "九个 agent 正文都必须可组装")

    def test_write_products_writes_files_and_is_byte_stable(self) -> None:
        first = assemble.assemble_all(
            self.manifests["codex"], self.header_spec, home=self.home
        )
        paths = assemble.write_products(first)

        for product, path in zip(first, paths):
            self.assertEqual(
                path.read_text(encoding="utf-8"), product["content"], "写盘内容必须与组装结果一致"
            )
        second = assemble.assemble_all(
            self.manifests["codex"], self.header_spec, home=self.home
        )
        self.assertEqual(
            [product["content"] for product in first],
            [product["content"] for product in second],
            "同一输入重复组装必须字节一致（否则 update 会误判人工改动）",
        )

    def test_dry_run_returns_paths_without_writing(self) -> None:
        products = assemble.assemble_all(
            self.manifests["claude-code"], self.header_spec, home=self.home
        )
        paths = assemble.write_products(products, dry_run=True)

        self.assertEqual(len(paths), len(products))
        self.assertTrue(all(not path.exists() for path in paths), "dry-run 不得写任何文件")

    def test_assemble_selected_agents_only(self) -> None:
        products = assemble.assemble_all(
            self.manifests["opencode"],
            self.header_spec,
            home=self.home,
            agents=["dev-flow-code"],
        )
        self.assertEqual([product["agent"] for product in products], ["dev-flow-code"])


class CodeBuddyManualPluginTests(unittest.TestCase):
    """CodeBuddy 5.0：primary 角色双注册，manual 插件包三文件。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.header_spec = adapters.load_header_spec()
        cls.manifest = adapters.load_manifest("codebuddy")

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.home = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def products(self, agent: str) -> list[dict[str, Any]]:
        return assemble.assemble_all(
            self.manifest, self.header_spec, home=self.home, agents=[agent]
        )

    def frontmatter(self, content: str) -> dict[str, Any]:
        head = content[4:].partition("\n---\n")[0]
        return yaml.safe_load(head)

    def plugin_version(self, agent: str, body: str) -> str:
        agents_dir = Path(self.temp.name) / "agents"
        agents_dir.mkdir(exist_ok=True)
        (agents_dir / (agent + ".md")).write_text(body, encoding="utf-8")
        products = assemble.assemble_all(
            self.manifest,
            self.header_spec,
            agents_dir=agents_dir,
            home=self.home,
            agents=[agent],
        )
        plugin = next(
            product for product in products if product.get("kind") == "manual-plugin-manifest"
        )
        return str(json.loads(plugin["content"])["version"])

    def test_primary_role_emits_subagent_and_manual_plugin(self) -> None:
        products = self.products("dev-flow")

        self.assertEqual(len(products), 4)
        self.assertEqual(products[0]["agent"], "dev-flow")
        self.assertEqual(
            products[0]["path"], self.home / ".codebuddy" / "agents" / "dev-flow.md"
        )
        self.assertEqual(
            {product.get("kind") for product in products[1:]},
            {"manual-agent", "manual-settings", "manual-plugin-manifest"},
        )
        self.assertTrue(
            all(str(product["agent"]).startswith("dev-flow@manual:") for product in products[1:])
        )

        sub_fields = self.frontmatter(products[0]["content"])
        self.assertEqual(sub_fields["agentMode"], "manual")
        self.assertNotIn("enabled", sub_fields)
        self.assertNotIn("enabledAutoRun", sub_fields)
        self.assertIn("Agent", sub_fields["tools"].split(","))
        self.assertIn("Read", sub_fields["tools"].split(","))

        manual = next(product for product in products if product.get("kind") == "manual-agent")
        self.assertEqual(
            manual["path"],
            self.home
            / ".codebuddy"
            / "manual-agents"
            / "plugins"
            / "dev-flow"
            / "agents"
            / "dev-flow.md",
        )
        manual_fields = self.frontmatter(manual["content"])
        self.assertNotIn("agentMode", manual_fields)
        self.assertNotIn("enabled", manual_fields)
        self.assertNotIn("enabledAutoRun", manual_fields)
        self.assertIn("Agent", manual_fields["tools"].split(","))

        plugin = next(
            product for product in products if product.get("kind") == "manual-plugin-manifest"
        )
        payload = json.loads(plugin["content"])
        self.assertEqual(payload["name"], "dev-flow")
        self.assertRegex(
            payload["version"],
            r"^0\.1\.0\+[0-9a-f]{12}$",
            "插件版本号应为「发布包版本+正文哈希」形态",
        )
        self.assertEqual(payload["agents"], ["./agents/dev-flow.md"])

        settings = next(
            product for product in products if product.get("kind") == "manual-settings"
        )
        self.assertEqual(json.loads(settings["content"]), {"agent": "dev-flow"})

    def test_subagent_role_has_no_manual_plugin(self) -> None:
        products = self.products("dev-flow-plan")
        self.assertEqual([product["agent"] for product in products], ["dev-flow-plan"])

    def test_plugin_version_changes_with_body(self) -> None:
        """正文改动必须产生新的插件版本号，否则 CodeBuddy 缓存不会重建。"""
        original = self.plugin_version("dev-flow", assemble.read_body("dev-flow"))
        changed = self.plugin_version("dev-flow", assemble.read_body("dev-flow") + "\n改")

        self.assertNotEqual(original, changed, "正文不同则插件版本号必须不同")

    def test_plugin_version_is_stable_for_same_body(self) -> None:
        """同一输入多次组装版本号一致，避免 update 误判为人工改动。"""
        first = self.plugin_version("dev-flow", assemble.read_body("dev-flow"))
        second = self.plugin_version("dev-flow", assemble.read_body("dev-flow"))

        self.assertEqual(first, second, "同一正文的插件版本号必须稳定")

    def test_non_dual_primary_keeps_manual_mode(self) -> None:
        header_spec = copy.deepcopy(self.header_spec)
        header_spec["agents"]["prd-flow"].pop("dualRegister", None)
        products = assemble.assemble_all(
            self.manifest, header_spec, home=self.home, agents=["prd-flow"]
        )
        self.assertEqual([product["agent"] for product in products], ["prd-flow"])
        fields = self.frontmatter(products[0]["content"])
        self.assertEqual(fields["agentMode"], "manual")
        self.assertFalse(any(product.get("manualAgent") for product in products))

    def test_marketplace_product_registers_dual_plugin(self) -> None:
        products = assemble.assemble_all(
            self.manifest, self.header_spec, home=self.home, agents=["dev-flow"]
        )
        marketplace = assemble.assemble_manual_marketplace(
            self.manifest, self.header_spec, products, self.home
        )
        self.assertIsNotNone(marketplace)
        assert marketplace is not None
        payload = json.loads(marketplace["content"])
        self.assertEqual(
            Path(marketplace["path"]),
            self.home
            / ".codebuddy"
            / "manual-agents"
            / ".codebuddy-plugin"
            / "marketplace.json",
        )
        entry = next(e for e in payload["plugins"] if e["name"] == "dev-flow")
        self.assertEqual(entry["source"], "./plugins/dev-flow")

    def test_marketplace_merge_preserves_foreign_entries(self) -> None:
        root = self.home / ".codebuddy" / "manual-agents" / ".codebuddy-plugin"
        root.mkdir(parents=True, exist_ok=True)
        (root / "marketplace.json").write_text(
            json.dumps(
                {
                    "name": "manual-agents",
                    "description": "keep me",
                    "plugins": [{"name": "MyAgent", "source": "./plugins/MyAgent"}],
                }
            ),
            encoding="utf-8",
        )
        products = assemble.assemble_all(
            self.manifest, self.header_spec, home=self.home, agents=["dev-flow"]
        )
        marketplace = assemble.assemble_manual_marketplace(
            self.manifest, self.header_spec, products, self.home
        )
        self.assertIsNotNone(marketplace)
        assert marketplace is not None
        payload = json.loads(marketplace["content"])
        names = {entry["name"] for entry in payload["plugins"]}
        self.assertTrue({"MyAgent", "dev-flow"}.issubset(names))
        self.assertEqual(payload["description"], "keep me")


class AssembleGuardTests(unittest.TestCase):
    """异常路径：缺正文、正文自带 frontmatter、空正文、非法 agent 名、未声明 agent。"""

    @classmethod
    def setUpClass(cls) -> None:
        cls.header_spec = adapters.load_header_spec()
        cls.manifest = adapters.load_manifest("opencode")

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_missing_body_file_blocks(self) -> None:
        with self.assertRaises(Blocked) as caught:
            assemble.assemble_all(self.manifest, self.header_spec, self.root, self.root)
        self.assertIn("assemble_missing_body", str(caught.exception))

    def test_body_with_frontmatter_blocks(self) -> None:
        with self.assertRaises(Blocked) as caught:
            assemble.assemble_agent(
                self.manifest,
                self.header_spec,
                AGENT,
                "---\nname: x\n---\n正文",
                self.root,
            )
        self.assertIn("assemble_body_has_frontmatter", str(caught.exception))

    def test_empty_body_blocks(self) -> None:
        with self.assertRaises(Blocked) as caught:
            assemble.assemble_agent(
                self.manifest, self.header_spec, AGENT, "   \n\t\n", self.root
            )
        self.assertIn("assemble_empty_body", str(caught.exception))

    def test_invalid_agent_name_blocks(self) -> None:
        with self.assertRaises(Blocked) as caught:
            assemble.assemble_agent(
                self.manifest, self.header_spec, "../evil", "# x\n", self.root
            )
        self.assertIn("invalid_agent_name", str(caught.exception))

    def test_undeclared_agent_blocks(self) -> None:
        with self.assertRaises(Blocked) as caught:
            assemble.assemble_all(
                self.manifest,
                self.header_spec,
                self.root,
                self.root,
                agents=["no-such-agent"],
            )
        self.assertIn("header_spec_missing_agent", str(caught.exception))

    def test_name_required_only_when_declared_in_field_map(self) -> None:
        codex = adapters.load_manifest("codex")
        with self.assertRaises(Blocked) as caught:
            assemble.render(codex, {"description": "y"}, "# x\n")
        self.assertIn("adapter_missing_field: name", str(caught.exception))

        rendered = assemble.render(
            self.manifest, {"description": "y", "mode": "subagent"}, "# x\n"
        )
        self.assertNotIn("name:", rendered, "field_map 未声明 name 时不得要求该字段")

    def test_unsupported_toml_value_blocks(self) -> None:
        manifest = dict(adapters.load_manifest("codex"))
        with self.assertRaises(Blocked) as caught:
            assemble.render(
                manifest, {"name": "x", "description": "y", "extra": None}, "# x\n"
            )
        self.assertIn("assemble_unsupported_value", str(caught.exception))


if __name__ == "__main__":
    unittest.main()
