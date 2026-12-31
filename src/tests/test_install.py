"""install 用例：基地只存状态、多工具组装、归属清单、dry-run 与冲突保护。

发布包用「复制真实 agents/adapters/templates + 最小 scripts 占位」构造：
真实数据目录保证组装链路被真数据驱动，最小 scripts 不含旧版 `_vendor`
（运行依赖已改由 `.venv` 承载，见任务 F-5）。版本文件由用例自建以保持解耦。
基地与工具发现目录均通过 `MY_HARNESS_HOME` 注入临时目录，绝不写真实主目录。
"""

from __future__ import annotations

import io
import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import _bootstrap  # noqa: F401  路径注入（scripts）

import adapters
import assemble
import bootstrap
import installation
import logging_setup
import render
from common import Blocked, DecisionRequired, sha

SRC_DIR = Path(__file__).resolve().parents[1]
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
HARNESS_PY = SRC_DIR / "scripts" / "harness.py"

TOOLS = ("opencode", "codebuddy", "claude-code", "codex")
EXTENSIONS = {
    "opencode": ".md",
    "codebuddy": ".md",
    "claude-code": ".md",
    "codex": ".toml",
}
PACKAGE_COPY_DIRS = ("agents", "adapters", "templates")
AGENT_COUNT = 9
VERSION_TEXT = "0.1.0"
_HEADER_SPEC = adapters.load_header_spec()
DUAL_AGENTS = tuple(
    name
    for name, role in _HEADER_SPEC["agents"].items()
    if role.get("dualRegister") is True
)
CODEBUDDY_PRODUCT_COUNT = AGENT_COUNT + len(DUAL_AGENTS) * 3 + 1
ALL_PRODUCT_COUNT = AGENT_COUNT * (len(TOOLS) - 1) + CODEBUDDY_PRODUCT_COUNT


def build_package(root: Path, *, with_vendor: bool = False) -> Path:
    """构造一个结构完整的发布包。

    Args:
        root: 临时目录（测试为每个用例独立创建）。
        with_vendor: 是否额外放入旧版 ``scripts/_vendor``（用于验证其被忽略）。

    Returns:
        发布包根目录：真实 agents/adapters/templates + 最小 scripts + VERSION。
    """
    package = root / "package"
    for name in PACKAGE_COPY_DIRS:
        shutil.copytree(SRC_DIR / name, package / name)
    scripts = package / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "harness.py").write_text("# 占位入口\n", encoding="utf-8")
    (scripts / "__pycache__").mkdir()
    (scripts / "__pycache__" / "stale.pyc").write_bytes(b"legacy")
    if with_vendor:
        (scripts / "_vendor").mkdir(parents=True)
        (scripts / "_vendor" / "keep.txt").write_text("vendor\n", encoding="utf-8")
    (package / "VERSION").write_text(VERSION_TEXT + "\n", encoding="utf-8")
    return package


def install_with(package: Path, **kwargs: Any) -> dict[str, Any]:
    """以指定发布包调用 install。

    Args:
        package: 发布包根目录。
        **kwargs: 其余入参（``tools`` / ``force`` / ``dry_run`` 等）。

    Returns:
        install 的摘要字典。
    """
    options = {"tools": TOOLS}
    options.update(kwargs)
    request = installation.InstallRequest(package=package, **options)
    return installation.install(request)


def discovery_path(tool: str, agent: str, root: Path) -> Path:
    """按 manifest 声明解析某工具下某个 agent 的成品路径。

    Args:
        tool: 工具名。
        agent: agent 名。
        root: 工具发现目录的用户根（临时目录）。

    Returns:
        成品文件路径。
    """
    manifest = adapters.load_manifest(tool)
    directory = adapters.discovery_dir(manifest, "user", root)
    return directory / (agent + EXTENSIONS[tool])


class InstallTestBase(unittest.TestCase):
    """install 用例基类：临时用户级根 + 临时发布包。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.package = build_package(self.root)
        patcher = mock.patch.dict(
            os.environ, {installation.HOME_ENV: str(self.home)}, clear=False
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def tearDown(self) -> None:
        self.temp.cleanup()

    @property
    def base(self) -> Path:
        """基地目录路径。"""
        return self.home / installation.BASE_DIR_NAME

    def manifest(self) -> dict[str, Any]:
        """读取基地归属清单。"""
        return json.loads(
            (self.base / installation.MANIFEST_NAME).read_text(encoding="utf-8")
        )


class InstallLayoutTests(InstallTestBase):
    """安装结果：基地只存状态、四工具成品与归属清单。"""

    def test_install_writes_four_tool_agents_and_manifest(self) -> None:
        result = install_with(self.package)

        self.assertEqual(result["tools"], list(TOOLS))
        self.assertFalse(result["dryRun"])
        self.assertFalse(result["unchanged"])
        self.assertEqual(result["conflicts"], [])

        # 第二层：用户级基地只存状态（归属清单 + 备份），不再落盘发布包代码。
        self.assertTrue(
            (self.base / installation.MANIFEST_NAME).is_file(),
            "基地必须写入归属清单",
        )
        self.assertFalse(
            (self.base / "runtime.local.json").exists(),
            "运行依赖已改由 .venv 承载，基地不再写 runtime.local.json",
        )

        # 第三层：四工具发现目录；CodeBuddy 的 dualRegister 角色额外产出 manual 插件三文件。
        declared = adapters.declared_agents(adapters.load_header_spec())
        self.assertEqual(len(declared), AGENT_COUNT)
        for tool in TOOLS:
            for agent in declared:
                self.assertTrue(
                    discovery_path(tool, agent, self.home).is_file(),
                    "缺少成品： " + tool + "/" + agent,
                )
        self.assertEqual(len(result["agents"]), ALL_PRODUCT_COUNT)
        for agent in DUAL_AGENTS:
            plugin = (
                self.home / ".codebuddy" / "manual-agents" / "plugins" / agent
            )
            self.assertTrue((plugin / ".codebuddy-plugin" / "plugin.json").is_file())
            self.assertTrue((plugin / "settings.json").is_file())
            self.assertTrue((plugin / "agents" / (agent + ".md")).is_file())
        marketplace = json.loads(
            (
                self.home
                / ".codebuddy"
                / "manual-agents"
                / ".codebuddy-plugin"
                / "marketplace.json"
            ).read_text(encoding="utf-8")
        )
        self.assertTrue(
            set(DUAL_AGENTS).issubset({entry["name"] for entry in marketplace["plugins"]})
        )
        self.assertEqual(
            result["manualSteps"],
            [
                "在 ~/.codebuddy/settings.json 启用 " + agent + "@manual-agents"
                for agent in DUAL_AGENTS
            ]
            + [installation.MANUAL_CACHE_REFRESH_HINT],
        )

        # 归属清单只存状态字段。
        manifest = self.manifest()
        self.assertEqual(manifest["version"], VERSION_TEXT)
        self.assertEqual(manifest["tools"], list(TOOLS))
        self.assertEqual(sorted(manifest["assembly"]), sorted(TOOLS))
        self.assertEqual(len(manifest["assembly"]["codex"]), AGENT_COUNT)

    def test_manifest_has_no_base_files_section(self) -> None:
        install_with(self.package)

        manifest = self.manifest()

        self.assertEqual(
            set(manifest),
            {"version", "tools", "assembly", "installedAt"},
            "归属清单只允许四个状态字段",
        )
        self.assertNotIn("files", manifest, "基地代码副本不再登记")
        self.assertNotIn("base", manifest, "源包路径不再登记")
        self.assertTrue(manifest["installedAt"], "安装时间必须记录")

    def test_install_does_not_copy_code_to_base(self) -> None:
        install_with(self.package)

        for name in ("VERSION", "agents", "adapters", "templates", "scripts"):
            self.assertFalse(
                (self.base / name).exists(),
                "基地不得再落盘发布包代码副本： " + name,
            )
        base_files = sorted(
            path.name for path in self.base.iterdir() if path.is_file()
        )
        self.assertEqual(
            base_files,
            [installation.MANIFEST_NAME],
            "基地根下只允许归属清单这一个状态文件",
        )

    def test_install_skips_vendor_directory_in_package(self) -> None:
        package = build_package(self.root / "vendor-pkg", with_vendor=True)
        result = install_with(package, tools=("opencode",))

        self.assertEqual(result["fileCounts"]["write"], 0, "基地无代码写项")
        self.assertFalse((self.base / "scripts").exists())

    def test_install_records_assembly_hashes(self) -> None:
        install_with(self.package)
        manifest = self.manifest()
        info = manifest["assembly"]["codex"]["dev-flow-code"]
        path = Path(info["path"])
        self.assertTrue(path.is_file())
        self.assertEqual(sha(path.read_bytes()), info["hash"])

    def test_install_reports_tool_downgrades(self) -> None:
        result = install_with(self.package)
        notes = result["downgrades"]
        self.assertTrue(notes, "四工具均有降级项，报告不得为空")
        codex_temp = [
            note
            for note in notes
            if note["tool"] == "codex" and note["field"] == "temperature"
        ]
        self.assertTrue(codex_temp, "codex 应把 temperature 降级为推理力度档位")
        self.assertIn(codex_temp[0]["to"], {"low", "medium", "high"})
        expected_keys = {"tool", "agent", "field", "from", "to", "reason"}
        self.assertEqual(set(codex_temp[0]), expected_keys)


class PluginCachePruneTests(InstallTestBase):
    """安装后清理 CodeBuddy manual 插件旧版本缓存与注册表过期条目。"""

    def cache_root(self) -> Path:
        manifest = adapters.load_manifest("codebuddy")
        return adapters.manual_plugin_cache_dir(manifest, self.home)

    def registry_path(self) -> Path:
        manifest = adapters.load_manifest("codebuddy")
        return adapters.manual_plugin_registry_file(manifest, self.home)

    def seed_stale(self, plugin: str, version: str = "0.1.0") -> Path:
        """预置一个旧版本缓存目录与对应注册表条目。"""
        stale = self.cache_root() / "manual-agents" / plugin / version
        stale.mkdir(parents=True)
        (stale / ".codebuddy-plugin").mkdir()
        (stale / ".codebuddy-plugin" / "plugin.json").write_text(
            json.dumps({"name": plugin, "version": version}), encoding="utf-8"
        )
        registry = self.registry_path()
        registry.parent.mkdir(parents=True, exist_ok=True)
        data: dict[str, Any] = {"version": 2, "plugins": {}}
        if registry.is_file():
            data = json.loads(registry.read_text(encoding="utf-8"))
        data["plugins"][plugin + "@manual-agents"] = [
            {
                "scope": "user",
                "installPath": str(stale),
                "version": version,
                "installedAt": "2026-01-01T00:00:00.000Z",
                "lastUpdated": "2026-01-01T00:00:00.000Z",
            }
        ]
        registry.write_text(json.dumps(data), encoding="utf-8")
        return stale

    def test_prunes_stale_cache_and_registry_entry(self) -> None:
        stale = self.seed_stale("bugfix-flow")
        plugin = "bugfix-flow"

        result = install_with(self.package, tools=("codebuddy",))

        self.assertFalse(stale.exists(), "旧版本缓存目录必须被删除")
        registry = json.loads(self.registry_path().read_text(encoding="utf-8"))
        self.assertNotIn(
            plugin + "@manual-agents", registry["plugins"], "过期注册表条目必须移除"
        )
        pruned = {item["plugin"] for item in result["prunedPlugins"]}
        self.assertIn(plugin, pruned)
        self.assertIn(installation.MANUAL_RESTART_HINT, result["manualSteps"])

    def test_prune_phase_event_is_loggable(self) -> None:
        self.seed_stale("bugfix-flow")
        events: list[dict[str, Any]] = []
        request = installation.InstallRequest(
            package=self.package, tools=("codebuddy",)
        )
        result = installation.install(
            request,
            log=lambda phase, **fields: events.append(
                logging_setup.event(
                    logging_setup.new_run("install", base=self.base),
                    phase,
                    **fields,
                    stream=io.StringIO(),
                )
            ),
        )

        phase = next(e for e in events if e["phase"] == "prune_plugin_cache")
        self.assertTrue(phase["status"].startswith("pruned:"))
        self.assertEqual(phase["status"], f"pruned:{len(result['prunedPlugins'])}")

    def test_keeps_current_version_cache(self) -> None:
        manifest = adapters.load_manifest("codebuddy")
        header = adapters.load_header_spec()
        products = assemble.assemble_all(
            manifest, header, home=self.home, agents=["bugfix-flow"]
        )
        plugin_manifest = next(
            item for item in products if item.get("kind") == "manual-plugin-manifest"
        )
        version = json.loads(plugin_manifest["content"])["version"]
        current = self.seed_stale("bugfix-flow", version)

        install_with(self.package, tools=("codebuddy",))

        self.assertTrue(current.exists(), "当前版本缓存目录必须保留")
        registry = json.loads(self.registry_path().read_text(encoding="utf-8"))
        self.assertIn("bugfix-flow@manual-agents", registry["plugins"])

    def test_does_not_touch_foreign_plugins(self) -> None:
        foreign = self.seed_stale("MyAgent")

        install_with(self.package, tools=("codebuddy",))

        self.assertTrue(foreign.exists(), "非本工具产出的插件缓存不得删除")
        registry = json.loads(self.registry_path().read_text(encoding="utf-8"))
        self.assertIn("MyAgent@manual-agents", registry["plugins"])

    def test_no_stale_cache_reports_empty_pruned(self) -> None:
        result = install_with(self.package, tools=("codebuddy",))

        self.assertEqual(result["prunedPlugins"], [])
        self.assertNotIn(installation.MANUAL_RESTART_HINT, result["manualSteps"])


class InstallDryRunTests(InstallTestBase):
    """dry-run：只回计划清单，不写任何文件。"""

    def test_dry_run_reports_plan_and_writes_nothing(self) -> None:
        result = install_with(self.package, tools=("opencode",), dry_run=True)

        self.assertTrue(result["dryRun"])
        self.assertEqual(result["tools"], ["opencode"])
        self.assertEqual(
            result["files"]["write"], [], "基地只存状态，不产生代码写项"
        )
        self.assertEqual(len(result["agents"]), AGENT_COUNT)
        self.assertIsNone(result["backup"])
        self.assertFalse(self.base.exists(), "dry-run 不得创建基地")
        self.assertFalse((self.home / ".config").exists(), "dry-run 不得写发现目录")


class InstallConflictTests(InstallTestBase):
    """归属与冲突：幂等、人工改动保护、他人文件不接管。"""

    def test_second_install_is_unchanged(self) -> None:
        install_with(self.package, tools=("opencode",))
        result = install_with(self.package, tools=("opencode",))

        self.assertTrue(result["unchanged"])
        self.assertIsNone(result["backup"])
        self.assertEqual(result["files"]["write"], [])
        backups = list((self.base / installation.BACKUPS_DIR_NAME).iterdir())
        self.assertEqual(len(backups), 1, "幂等安装不应再产生备份")

    def test_modified_agent_requires_force(self) -> None:
        install_with(self.package, tools=("opencode",))
        target = discovery_path("opencode", "dev-flow-code", self.home)
        original = target.read_text(encoding="utf-8")
        target.write_text(original + "\n人工补充\n", encoding="utf-8")

        with self.assertRaises(Blocked) as blocked:
            install_with(self.package, tools=("opencode",))
        self.assertTrue(str(blocked.exception).startswith("managed_conflict"))

        result = install_with(self.package, tools=("opencode",), force=True)
        self.assertFalse(result["unchanged"])
        self.assertEqual(target.read_text(encoding="utf-8"), original)

    def test_unowned_agent_file_is_not_taken_over(self) -> None:
        directory = discovery_path("opencode", "dev-flow-code", self.home).parent
        directory.mkdir(parents=True)
        target = discovery_path("opencode", "dev-flow-code", self.home)
        target.write_text("用户自建内容\n", encoding="utf-8")

        with self.assertRaises(Blocked) as blocked:
            install_with(self.package, tools=("opencode",))
        self.assertTrue(str(blocked.exception).startswith("unowned_conflict"))
        self.assertEqual(target.read_text(encoding="utf-8"), "用户自建内容\n")
        self.assertFalse(self.base.exists(), "冲突阻断时不得落盘基地")

        install_with(self.package, tools=("opencode",), force=True)
        self.assertIn("description:", target.read_text(encoding="utf-8"))


class SubsetInstallManifestTests(InstallTestBase):
    """子集安装：归属清单是累计集合，只改写选中成品、不放弃其它登记。"""

    def test_subset_install_keeps_other_agent_registrations(self) -> None:
        install_with(self.package, tools=("opencode",))
        declared = adapters.declared_agents(adapters.load_header_spec())
        body = self.package / "agents" / "prd-flow.md"
        body.write_text(
            body.read_text(encoding="utf-8") + "\n子集安装新增段落\n", encoding="utf-8"
        )

        result = install_with(
            self.package, tools=("opencode",), agents=("prd-flow",)
        )

        self.assertFalse(result["unchanged"], "成品内容变化时必须真实写盘")
        self.assertEqual(len(result["agents"]), 1, "摘要只报本次组装的成品")
        manifest = self.manifest()
        self.assertEqual(
            sorted(manifest["assembly"]["opencode"]),
            sorted(declared),
            "子集安装不得抹掉其它 agent 的归属登记",
        )
        self.assertEqual(manifest["tools"], ["opencode"])

        again = install_with(self.package, tools=("opencode",), agents=("prd-flow",))
        self.assertTrue(again["unchanged"], "同子集重跑必须幂等，不反复写盘")

        removed = installation.uninstall(installation.UninstallRequest())

        self.assertTrue(removed["full"])
        directory = discovery_path("opencode", "prd-flow", self.home).parent
        self.assertEqual(
            sorted(path.name for path in directory.iterdir()),
            [],
            "全量卸载后工具目录不得残留成品",
        )

    def test_tool_subset_install_keeps_other_tools_registered(self) -> None:
        install_with(self.package, tools=("opencode", "codex"))

        result = install_with(self.package, tools=("opencode",))

        self.assertTrue(result["unchanged"], "工具子集安装不改磁盘状态时必须幂等")
        self.assertEqual(
            self.manifest()["tools"],
            ["opencode", "codex"],
            "工具子集安装不得抹掉其它工具的登记",
        )

    def test_alternating_tool_subsets_are_unchanged(self) -> None:
        install_with(self.package, tools=("opencode", "codex"))

        for tools in (("opencode",), ("codex",), ("opencode",)):
            with self.subTest(tools=tools):
                result = install_with(self.package, tools=tools)
                self.assertTrue(result["unchanged"], "交替子集安装不得反复写盘")
                self.assertIsNone(result["backup"], "交替子集安装不得新增备份")
                self.assertEqual(
                    self.manifest()["tools"],
                    ["opencode", "codex"],
                    "归属清单的工具顺序必须以旧清单为基准",
                )
        backups = list((self.base / installation.BACKUPS_DIR_NAME).iterdir())
        self.assertEqual(len(backups), 1, "只有首次安装产生备份")

    def test_subset_install_tolerates_manual_edit_on_other_agent(self) -> None:
        install_with(self.package, tools=("opencode",))
        declared = adapters.declared_agents(adapters.load_header_spec())
        edited = discovery_path("opencode", "dev-flow", self.home)
        edited.write_text(
            edited.read_text(encoding="utf-8") + "\n人工补充\n", encoding="utf-8"
        )
        body = self.package / "agents" / "prd-flow.md"
        body.write_text(
            body.read_text(encoding="utf-8") + "\n子集安装新增段落\n", encoding="utf-8"
        )

        result = install_with(self.package, tools=("opencode",), agents=("prd-flow",))

        self.assertFalse(result["unchanged"], "成品内容变化时必须真实写盘")
        self.assertEqual(
            sorted(self.manifest()["assembly"]["opencode"]),
            sorted(declared),
            "子集安装不得抹掉其它 agent 的归属登记",
        )
        self.assertIn(
            "人工补充",
            edited.read_text(encoding="utf-8"),
            "非目标成品的人工改动必须保留，不得阻断也不得覆盖",
        )
        self.assertIn(
            "子集安装新增段落",
            discovery_path("opencode", "prd-flow", self.home).read_text(
                encoding="utf-8"
            ),
            "子集安装必须真实写盘",
        )

    def test_tool_subset_install_tolerates_manual_edit_on_other_tool(self) -> None:
        install_with(self.package, tools=("opencode", "codex"))
        edited = discovery_path("opencode", "dev-flow", self.home)
        edited.write_text(
            edited.read_text(encoding="utf-8") + "\n人工补充\n", encoding="utf-8"
        )
        body = self.package / "agents" / "prd-flow.md"
        body.write_text(
            body.read_text(encoding="utf-8") + "\n工具子集新增段落\n", encoding="utf-8"
        )

        result = install_with(self.package, tools=("codex",))

        self.assertFalse(result["unchanged"], "成品内容变化时必须真实写盘")
        self.assertEqual(
            self.manifest()["tools"],
            ["opencode", "codex"],
            "工具子集安装不得抹掉其它工具的登记",
        )
        self.assertIn(
            "人工补充",
            edited.read_text(encoding="utf-8"),
            "非目标工具成品的人工改动必须保留",
        )
        self.assertIn(
            "工具子集新增段落",
            discovery_path("codex", "prd-flow", self.home).read_text(encoding="utf-8"),
            "工具子集安装必须真实写盘",
        )

    def test_manual_edit_on_target_agent_still_blocks_without_force(self) -> None:
        install_with(self.package, tools=("opencode",))
        target = discovery_path("opencode", "prd-flow", self.home)
        body = self.package / "agents" / "prd-flow.md"
        body.write_text(
            body.read_text(encoding="utf-8") + "\n子集安装新增段落\n", encoding="utf-8"
        )
        target.write_text(
            target.read_text(encoding="utf-8") + "\n人工补充\n", encoding="utf-8"
        )

        with self.assertRaises(Blocked) as blocked:
            install_with(self.package, tools=("opencode",), agents=("prd-flow",))
        self.assertTrue(
            str(blocked.exception).startswith("managed_conflict"),
            "本次目标成品被人工改动时仍须按归属冲突阻断",
        )

        result = install_with(
            self.package, tools=("opencode",), agents=("prd-flow",), force=True
        )
        self.assertFalse(result["unchanged"])
        self.assertNotIn(
            "人工补充",
            target.read_text(encoding="utf-8"),
            "--force 明确覆盖本次目标成品",
        )


class ManifestHashTests(InstallTestBase):
    """归属清单哈希比对：相对路径按基地目录兜底解析（与 doctor 口径一致）。"""

    def test_hash_issues_resolves_relative_paths_against_base(self) -> None:
        self.base.mkdir(parents=True)
        content = b"# fixture\n"
        (self.base / "fixture.md").write_bytes(content)
        manifest = {
            "assembly": {
                "opencode": {
                    "fixture": {"path": "fixture.md", "hash": sha(content)}
                }
            }
        }

        self.assertEqual(
            installation.hash_issues(self.base, manifest),
            [],
            "相对路径必须按基地目录解析，不得按当前工作目录误报",
        )

        absent = {
            "assembly": {
                "opencode": {
                    "fixture": {"path": "absent.md", "hash": sha(content)}
                }
            }
        }
        self.assertEqual(
            [item["path"] for item in installation.hash_issues(self.base, absent)],
            [str(self.base / "absent.md")],
            "解析后的路径必须是基地内的绝对路径",
        )


class InstallGuardTests(InstallTestBase):
    """前置校验：工具选择、工具名、源包完整性与维护标记。"""

    def test_install_requires_explicit_tool_selection(self) -> None:
        with self.assertRaises(DecisionRequired) as required:
            install_with(self.package, tools=())
        self.assertIn("select_tool_required", str(required.exception))
        self.assertIn("opencode", str(required.exception))

    def test_install_rejects_unknown_tool(self) -> None:
        for name in ("no-such-tool", "../etc"):
            with self.subTest(tool=name):
                with self.assertRaises(Blocked) as blocked:
                    install_with(self.package, tools=(name,))
                self.assertTrue(str(blocked.exception).startswith("unknown_tool"))

    def test_install_blocks_incomplete_package(self) -> None:
        broken = FIXTURE_DIR / "incomplete-package"
        with self.assertRaises(Blocked) as blocked:
            install_with(broken, tools=("opencode",))
        self.assertIn("incomplete_package", str(blocked.exception))

    def test_install_blocks_when_maintenance_marker_present(self) -> None:
        self.base.mkdir(parents=True)
        (self.base / installation.MAINTENANCE_NAME).write_text("{}", encoding="utf-8")
        with self.assertRaises(Blocked) as blocked:
            install_with(self.package, tools=("opencode",))
        self.assertTrue(
            str(blocked.exception).startswith("maintenance_recovery_required")
        )


class InstallCommandTests(InstallTestBase):
    """命令层接线：install 经 harness 分派后输出 JSON 且退出码为 0。"""

    def test_install_command_returns_json_and_exit_0(self) -> None:
        completed = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(HARNESS_PY),
                "install",
                "--dry-run",
                "--tools",
                "opencode",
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
        self.assertEqual(payload["operation"], "install")
        self.assertEqual(payload["status"], "passed")
        self.assertTrue(payload["data"]["dryRun"])
        self.assertEqual(len(payload["data"]["agents"]), AGENT_COUNT)

    def test_install_command_rejects_positional_argument(self) -> None:
        completed = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(HARNESS_PY),
                "install",
                "多余参数",
                "--tools",
                "opencode",
                "--package",
                str(self.package),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )
        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertTrue(payload["reasonCodes"][0].startswith("invalid_arguments"))


class InstallTests(unittest.TestCase):
    """命令层参数统一、摘要瘦身、运行环境清理与 agent 筛选。"""

    def test_package_has_no_vendor_or_runtime_file(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / "home"
            home.mkdir()
            package = build_package(root)
            self.assertFalse((package / "scripts" / "_vendor").exists())
            with mock.patch.dict(
                os.environ, {installation.HOME_ENV: str(home)}, clear=False
            ):
                result = installation.install(
                    installation.InstallRequest(
                        package=package, tools=("opencode",)
                    )
                )
            base = home / installation.BASE_DIR_NAME
            self.assertFalse(
                (base / "runtime.local.json").exists(),
                "基地不得再生成 runtime.local.json",
            )
            self.assertFalse(
                (base / "scripts").exists(),
                "基地不得落盘脚本副本（_vendor 已改由 .venv 承载）",
            )
            self.assertEqual(result["fileCounts"]["write"], 0)

    def test_summary_reports_no_base_file_writes(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / "home"
            home.mkdir()
            package = build_package(root)
            with mock.patch.dict(
                os.environ, {installation.HOME_ENV: str(home)}, clear=False
            ):
                result = installation.install(
                    installation.InstallRequest(
                        package=package, tools=("opencode",), dry_run=True
                    )
                )
        counts = result["fileCounts"]
        self.assertEqual(
            set(counts.values()), {0}, "基地只存状态，文件计数恒为 0"
        )
        plain = render.human_summary("install", "passed", [], result)
        self.assertNotIn("文件：", plain, "无基地写项时摘要不显示文件行")
        self.assertIn("成品：", plain)

    def test_agent_prefix_and_default_all(self) -> None:
        declared = adapters.declared_agents(adapters.load_header_spec())
        expected_prefix = [name for name in declared if name.startswith("dev")]
        self.assertGreater(len(expected_prefix), 1, "dev* 前缀应命中多个声明")
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            home = root / "home"
            home.mkdir()
            package = build_package(root)
            environment = dict(os.environ)
            environment[installation.HOME_ENV] = str(home)
            prefixed = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    str(HARNESS_PY),
                    "install",
                    "--dry-run",
                    "--tools",
                    "opencode",
                    "--agent",
                    "dev*",
                    "--package",
                    str(package),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                env=environment,
            )
            default = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    str(HARNESS_PY),
                    "install",
                    "--dry-run",
                    "--tools",
                    "opencode",
                    "--package",
                    str(package),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
                env=environment,
            )
        self.assertEqual(prefixed.returncode, 0, prefixed.stderr)
        self.assertEqual(default.returncode, 0, default.stderr)
        prefix_agents = sorted(
            item["agent"] for item in json.loads(prefixed.stdout)["data"]["agents"]
        )
        default_agents = sorted(
            item["agent"] for item in json.loads(default.stdout)["data"]["agents"]
        )
        self.assertEqual(prefix_agents, sorted(expected_prefix))
        self.assertEqual(default_agents, sorted(declared))

    def test_install_uses_tools_flag(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            root = Path(temp)
            package = build_package(root)
            completed = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    str(HARNESS_PY),
                    "install",
                    "--dry-run",
                    "--tools",
                    "opencode,codex",
                    "--package",
                    str(package),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["data"]["tools"], ["opencode", "codex"])
        self.assertTrue(payload["data"]["dryRun"])

    def test_install_rejects_legacy_tool_flag(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            package = build_package(Path(temp))
            completed = subprocess.run(
                [
                    sys.executable,
                    "-X",
                    "utf8",
                    str(HARNESS_PY),
                    "install",
                    "--dry-run",
                    "--tool",
                    "opencode",
                    "--package",
                    str(package),
                ],
                capture_output=True,
                text=True,
                encoding="utf-8",
                check=False,
            )
        self.assertEqual(completed.returncode, 2)
        self.assertTrue(
            json.loads(completed.stdout)["reasonCodes"][0].startswith(
                "invalid_arguments"
            )
        )


class InstallVenvTests(unittest.TestCase):
    """install / update 运行时准备：建 venv、对齐依赖与 re-exec。"""

    def setUp(self) -> None:
        self.base = Path(tempfile.gettempdir()) / "my-harness-install-venv-test"
        self.package = SRC_DIR

    def make_hooks(
        self, *, exists: bool
    ) -> tuple[bootstrap.BootstrapHooks, dict[str, list[object]]]:
        """构造记录调用的引导替身。

        Args:
            exists: venv 是否已就绪。

        Returns:
            ``(hooks, calls)``，calls 记录各执行点入参。
        """
        calls: dict[str, list[object]] = {
            "create_venv": [],
            "install": [],
            "reexec": [],
        }

        def create_venv(path: Path) -> Path:
            calls["create_venv"].append(path)
            return bootstrap.venv_python(path.parent)

        def install(python: Path, requirements: Path) -> None:
            calls["install"].append((python, requirements))

        def reexec(python: Path, argv: tuple[str, ...]) -> int:
            calls["reexec"].append((python, tuple(argv)))
            return 0

        hooks = bootstrap.BootstrapHooks(
            lambda _path: exists, lambda _path: True, create_venv, install, reexec
        )
        return hooks, calls

    def test_install_creates_venv_then_reexec(self) -> None:
        hooks, calls = self.make_hooks(exists=False)
        request = installation.InstallRequest(
            package=self.package, tools=("opencode",), base=self.base
        )

        outcome = installation.prepare_install_runtime(request, hooks)

        self.assertEqual(outcome["result"], bootstrap.RESULT_BOOTSTRAPPED)
        self.assertEqual(calls["create_venv"], [bootstrap.venv_dir(self.base)])
        self.assertEqual(
            calls["install"],
            [(bootstrap.venv_python(self.base), bootstrap.REQUIREMENTS_FILE)],
        )
        self.assertEqual(
            calls["reexec"],
            [
                (
                    bootstrap.venv_python(self.base),
                    (
                        "install",
                        "--tools",
                        "opencode",
                        "--package",
                        str(self.package),
                    ),
                )
            ],
        )

    def test_existing_venv_aligns_requirements_before_reexec(self) -> None:
        hooks, calls = self.make_hooks(exists=True)
        request = installation.InstallRequest(
            package=self.package, tools=("codex",), base=self.base
        )

        outcome = installation.prepare_install_runtime(request, hooks)

        self.assertEqual(outcome["result"], bootstrap.RESULT_READY)
        self.assertEqual(calls["create_venv"], [])
        self.assertEqual(
            calls["install"],
            [(bootstrap.venv_python(self.base), bootstrap.REQUIREMENTS_FILE)],
        )
        self.assertEqual(len(calls["reexec"]), 1)

    def test_install_argv_includes_explicit_flags(self) -> None:
        request = installation.InstallRequest(
            package=self.package,
            tools=("opencode", "codex"),
            force=True,
            dry_run=True,
        )
        self.assertEqual(
            installation.install_argv(request),
            (
                "install",
                "--tools",
                "opencode,codex",
                "--package",
                str(self.package),
                "--force",
                "--dry-run",
            ),
        )


if __name__ == "__main__":
    unittest.main()
