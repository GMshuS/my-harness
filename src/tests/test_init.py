"""init 用例：基地检测、骨架生成、四配置播种、模板候选、幂等与 force 覆盖。

发布包用「真实 config 样例 + 模板库夹具 + 最小基地标记」构造；基地路径经
MY_HARNESS_HOME 注入临时目录，绝不写真实主目录。验收用例：
test_init_generates_four_configs_and_is_idempotent。
"""

from __future__ import annotations

import argparse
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

import init
import installation
import tty_guide
from common import Blocked, DecisionRequired

SRC_DIR = Path(__file__).resolve().parents[1]
HARNESS_PY = SRC_DIR / "scripts" / "harness.py"
FIXTURE_DIR = Path(__file__).resolve().parent / "fixtures"
TEMPLATE_LIBRARY = FIXTURE_DIR / "template-library"
FOUR_CONFIGS = ("schema.yaml", "config.yaml", "config.local.yaml", "schema.json")


class TtyStream(io.StringIO):
    """带 isatty 开关的内存文本流，用于隔离引导交互。"""

    def __init__(self, initial_value: str = "") -> None:
        """构造文本流。

        Args:
            initial_value: 初始文本。
        """
        super().__init__(initial_value)

    def isatty(self) -> bool:
        """返回 True，模拟交互终端。"""
        return True


def build_package(root: Path) -> Path:
    """构造发布包：真实 config 样例 + 模板库夹具。

    Args:
        root: 临时根目录。

    Returns:
        发布包根目录（含 config/ 与 templates/）。
    """
    package = root / "package"
    shutil.copytree(SRC_DIR / "config", package / "config")
    shutil.copytree(TEMPLATE_LIBRARY, package / "templates")
    return package


def mark_installed(home: Path) -> Path:
    """在临时用户级根下造一个最小可识别的基地（归属清单 + .venv）。

    Args:
        home: 用户级根。

    Returns:
        基地目录。
    """
    base = home / installation.BASE_DIR_NAME
    (base / installation.VENV_DIR_NAME).mkdir(parents=True)
    manifest = {
        "version": "0.1.0",
        "tools": ["opencode"],
        "assembly": {
            "opencode": {
                "dev-flow-code": {
                    "path": str(home / ".opencode" / "agents" / "dev-flow-code.md"),
                    "hash": "0" * 64,
                }
            }
        },
        "installedAt": "2026-01-01T00:00:00+00:00",
    }
    (base / installation.MANIFEST_NAME).write_text(
        json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
    )
    return base


class InitBase(unittest.TestCase):
    """init 用例基类：临时根目录、已装基地、临时发布包。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.base = mark_installed(self.home)
        self.package = build_package(self.root)
        patcher = mock.patch.dict(
            os.environ, {installation.HOME_ENV: str(self.home)}, clear=False
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    def make_request(self, **kwargs: Any) -> init.InitRequest:
        """构造 init 请求，默认选定两类模板。

        Args:
            **kwargs: 覆盖默认字段。

        Returns:
            InitRequest 实例。
        """
        options: dict[str, Any] = {
            "workspace": self.workspace,
            "package": self.package,
            "template_dev": "dev-standard",
            "template_prd": "prd-standard",
            "template": "spec:spec-standard",
        }
        options.update(kwargs)
        return init.InitRequest(**options)

    @property
    def project(self) -> Path:
        """项目骨架目录。"""
        return self.workspace / init.PROJECT_DIR_NAME


class InitLayoutTests(InitBase):
    """骨架与四配置：播种、幂等、模板选择写入。"""

    def test_init_generates_four_configs_and_is_idempotent(self) -> None:
        result = init.init(self.make_request())

        self.assertFalse(result["dryRun"])
        self.assertFalse(result["unchanged"])
        for name in FOUR_CONFIGS:
            self.assertTrue((self.project / name).is_file(), "缺少配置： " + name)

        declaration = (self.project / "schema.yaml").read_text(encoding="utf-8")
        self.assertIn('prd: "prd-standard@1.0"', declaration)
        self.assertIn('dev: "dev-standard@1.0"', declaration)

        second = init.init(self.make_request())
        self.assertTrue(second["unchanged"], "二次 init 必须幂等")
        self.assertIsNone(second["backup"])

    def test_template_choice_written_as_name_at_version(self) -> None:
        result = init.init(self.make_request(template_dev="dev-standard@1.0"))

        self.assertEqual(result["selected"]["dev"], "dev-standard@1.0")
        declaration = (self.project / "schema.yaml").read_text(encoding="utf-8")
        self.assertIn('dev: "dev-standard@1.0"', declaration)
        self.assertIn('test: null', declaration)

    def test_project_dir_name_matches_configuration(self) -> None:
        # 延迟导入：configuration 依赖 jsonschema，由基地 .venv 提供。
        try:
            import configuration
        except ImportError:
            self.skipTest("configuration 依赖 .venv 中的 jsonschema，当前解释器不可用")
        self.assertEqual(init.PROJECT_DIR_NAME, configuration.PROJECT_DIR_NAME)


class InitTemplateTests(InitBase):
    """模板候选：扫描、未知名、缺元信息、未选定决策。"""

    def test_candidates_list_dev_and_prd(self) -> None:
        result = init.init(self.make_request())

        self.assertEqual(len(result["candidates"]["prd"]), 1)
        self.assertEqual(len(result["candidates"]["dev"]), 1)
        self.assertEqual(result["candidates"]["test"], [])
        names = {item["name"] for item in result["candidates"]["dev"]}
        self.assertEqual(names, {"dev-standard"})
        self.assertEqual(
            set(result["candidates"]["prd"][0]),
            set(init.CANDIDATE_FIELDS) | {"path"},
        )

    def test_unknown_template_blocked(self) -> None:
        with self.assertRaises(Blocked) as blocked:
            init.init(self.make_request(template_dev="not-exist"))
        self.assertTrue(str(blocked.exception).startswith("unknown_template"))

    def test_ambiguous_template_blocked(self) -> None:
        # 同类别放两份同名模板，按名称选即产生歧义。
        duplicate = self.package / "templates" / "dev" / "dev-standard-copy.md"
        source = self.package / "templates" / "dev" / "dev-standard.md"
        duplicate.write_text(
            source.read_text(encoding="utf-8").replace(
                "version: 1.0", "version: 2.0", 1
            ),
            encoding="utf-8",
        )
        with self.assertRaises(Blocked) as blocked:
            init.init(self.make_request(template_dev="dev-standard"))
        self.assertTrue(str(blocked.exception).startswith("ambiguous_template"))

    def test_bad_frontmatter_blocked(self) -> None:
        (self.package / "templates" / "dev" / "broken.md").write_text(
            "no frontmatter\n", encoding="utf-8"
        )
        with self.assertRaises(Blocked) as blocked:
            init.init(self.make_request())
        self.assertTrue(
            str(blocked.exception).startswith("template_missing_frontmatter")
        )

    def test_unselected_template_requires_decision(self) -> None:
        with self.assertRaises(DecisionRequired) as required:
            init.init(
                self.make_request(template_dev=None, template_prd=None, template=None)
            )
        self.assertIn("template_selection_required", str(required.exception))
        self.assertIn("prd,dev,spec", str(required.exception))
        self.assertIn("candidates", required.exception.data)
        self.assertFalse(self.project.exists(), "要求人工决定时不得落盘骨架")


class InitGuardTests(InitBase):
    """前置校验、dry-run、force 覆盖与写边界。"""

    def test_requires_installed_base(self) -> None:
        shutil.rmtree(self.base)
        with self.assertRaises(Blocked) as blocked:
            init.init(self.make_request())
        self.assertTrue(str(blocked.exception).startswith("installation_required"))

    def test_requires_manifest_assembly_and_venv(self) -> None:
        venv = self.base / installation.VENV_DIR_NAME
        venv.rename(self.root / "venv-moved")
        with self.assertRaises(Blocked) as blocked:
            init.init(self.make_request())
        self.assertTrue(str(blocked.exception).startswith("installation_required"))

        (self.root / "venv-moved").rename(venv)
        (self.base / installation.MANIFEST_NAME).unlink()
        with self.assertRaises(Blocked) as blocked:
            init.init(self.make_request())
        self.assertTrue(str(blocked.exception).startswith("installation_required"))

    def test_missing_config_template_blocked(self) -> None:
        (self.package / "config" / "schema.example.yaml").unlink()
        with self.assertRaises(Blocked) as blocked:
            init.init(self.make_request())
        self.assertTrue(str(blocked.exception).startswith("missing_config_template"))

    def test_dry_run_lists_plan_and_candidates_without_write(self) -> None:
        result = init.init(self.make_request(dry_run=True))

        self.assertTrue(result["dryRun"])
        self.assertFalse(result["unchanged"])
        self.assertEqual(len(result["configs"]), 4)
        self.assertTrue(result["candidates"]["dev"])
        self.assertFalse(self.project.exists(), "dry-run 不得建骨架")
        self.assertIsNone(result["backup"])

    def test_dry_run_without_template_still_passes(self) -> None:
        request = self.make_request(
            dry_run=True, template_dev=None, template_prd=None
        )
        result = init.init(request)

        self.assertTrue(result["dryRun"])
        self.assertIsNone(result["selected"]["dev"])
        self.assertFalse(self.project.exists())

    def test_existing_config_preserved_without_force(self) -> None:
        init.init(self.make_request())
        declaration = self.project / "schema.yaml"
        declaration.write_text("version: 1\n# 手工改动\n", encoding="utf-8")

        result = init.init(self.make_request())

        actions = {item["name"]: item["action"] for item in result["configs"]}
        self.assertEqual(
            actions[init.SCHEMA_TARGET],
            "update_templates",
            "显式选择模板时必须写入（缺 templates 块时补块），不得静默吞掉选择",
        )
        text = declaration.read_text(encoding="utf-8")
        self.assertTrue(
            text.startswith("version: 1\n# 手工改动\n"),
            "已存在的手工内容必须原样保留",
        )
        self.assertIn(
            'templates:\n  prd: "prd-standard@1.0"\n  dev: "dev-standard@1.0"\n  spec: "spec-standard@1.0"\n',
            text,
            "缺块时在文末补出 templates 段并写入本次选择",
        )

    def test_force_overwrites_and_backs_up(self) -> None:
        init.init(self.make_request())
        declaration = self.project / "schema.yaml"
        declaration.write_text("version: 1\n# 手工改动\n", encoding="utf-8")

        result = init.init(self.make_request(force=True))

        self.assertFalse(result["unchanged"])
        self.assertTrue(result["backup"], "force 覆盖必须先备份")
        self.assertIn("prd-standard@1.0", declaration.read_text(encoding="utf-8"))
        backup_dir = self.base / installation.BACKUPS_DIR_NAME
        backups = list(backup_dir.iterdir())
        self.assertTrue(any(item.name.startswith("init-") for item in backups))

    def test_force_decision_not_required_when_templates_given(self) -> None:
        # 即便 schema.yaml 由 force 重建，给定模板不应触发人工决定。
        init.init(self.make_request())
        result = init.init(self.make_request(force=True))
        self.assertFalse(result["unchanged"])


class InitCliTests(InitBase):
    """命令层接线：init 经 harness 分派后输出 JSON 与退出码。"""

    def run_cli(self, *arguments: str) -> subprocess.CompletedProcess[str]:
        """运行 harness 子进程，注入临时用户级根。

        Args:
            arguments: 传给 harness.py 的参数。

        Returns:
            完成结果。
        """
        env = dict(os.environ)
        env[installation.HOME_ENV] = str(self.home)
        return subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(HARNESS_PY),
                "init",
                *arguments,
                "--workspace",
                str(self.workspace),
                "--package",
                str(self.package),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
        )

    def test_init_command_returns_json_and_exit_0(self) -> None:
        completed = self.run_cli(
            "--template-dev", "dev-standard",
            "--template-prd", "prd-standard",
            "--template", "spec:spec-standard",
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["operation"], "init")
        self.assertEqual(payload["status"], "passed")
        self.assertEqual(len(payload["data"]["configs"]), 4)

    def test_init_command_without_template_returns_decision_exit_3(self) -> None:
        completed = self.run_cli()
        self.assertEqual(completed.returncode, 3, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "blocked")
        self.assertTrue(payload["data"]["candidates"]["dev"])
        self.assertEqual(payload["data"]["missing"], ["prd", "dev", "spec"])

    def test_init_without_workspace_uses_current_directory(self) -> None:
        env = dict(os.environ)
        env[installation.HOME_ENV] = str(self.home)
        completed = subprocess.run(
            [
                sys.executable,
                "-X",
                "utf8",
                str(HARNESS_PY),
                "init",
                "--package",
                str(self.package),
                "--template-dev",
                "dev-standard",
                "--template-prd",
                "prd-standard",
                "--template",
                "spec:spec-standard",
            ],
            cwd=str(self.workspace),
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(
            Path(payload["data"]["workspace"]), self.workspace.resolve()
        )
        self.assertTrue((self.project / "schema.yaml").is_file())


class InitTests(InitBase):
    """统一 --template 参数与 .gitignore 播种：跨类别模糊匹配、幂等、无 flow-state。"""

    def test_writes_gitignore_and_no_flow_state(self) -> None:
        result = init.init(self.make_request())

        gitignore = self.project / init.GITIGNORE_NAME
        self.assertTrue(gitignore.is_file(), "init 必须播种 my-harness/.gitignore")
        self.assertEqual(result["gitignore"]["action"], "create")
        self.assertEqual(Path(result["gitignore"]["path"]), gitignore)
        text = gitignore.read_text(encoding="utf-8")
        lines = [line.strip() for line in text.splitlines()]
        self.assertIn("config.local.yaml", lines, ".gitignore 必须忽略个人配置")
        self.assertEqual(
            list(self.project.glob("*-flow-state.json")),
            [],
            "init 不得写任何 *-flow-state.json",
        )

        second = init.init(self.make_request())

        self.assertTrue(second["unchanged"], "二次 init 必须幂等")
        self.assertEqual(second["gitignore"]["action"], "keep")
        self.assertEqual(
            [line.strip() for line in text.splitlines()],
            lines,
            "幂等重跑不得改动 .gitignore",
        )

    def test_gitignore_merges_existing_lines_without_force(self) -> None:
        self.project.mkdir(parents=True)
        gitignore = self.project / init.GITIGNORE_NAME
        gitignore.write_text("# 手工维护\nbuild/\n", encoding="utf-8")

        result = init.init(self.make_request())

        self.assertEqual(result["gitignore"]["action"], "update")
        text = gitignore.read_text(encoding="utf-8")
        self.assertIn("# 手工维护", text, "合并时不得丢用户已有行")
        self.assertIn("build/", text, "合并时不得丢用户已有行")
        self.assertIn("config.local.yaml", text)

        again = init.init(self.make_request())
        self.assertEqual(again["gitignore"]["action"], "keep")
        self.assertEqual(
            gitignore.read_text(encoding="utf-8").count("config.local.yaml"),
            1,
            "按行合并必须幂等，不得重复追加",
        )

    def test_dry_run_plans_gitignore_without_writing(self) -> None:
        result = init.init(self.make_request(dry_run=True))

        self.assertEqual(result["gitignore"]["action"], "create")
        self.assertFalse((self.project / init.GITIGNORE_NAME).exists())

    def test_unified_template_fuzzy_match(self) -> None:
        chosen = init.init(
            self.make_request(
                template_dev=None,
                template_prd=None,
                template="DEV-STANDARD,prd-standard,spec-standard",
            )
        )

        self.assertEqual(chosen["selected"]["dev"], "dev-standard@1.0")
        self.assertEqual(chosen["selected"]["prd"], "prd-standard@1.0")
        self.assertEqual(chosen["selected"]["spec"], "spec-standard@1.0")
        self.assertIn(
            'dev: "dev-standard@1.0"',
            (self.project / "schema.yaml").read_text(encoding="utf-8"),
        )

        prd_only = init.init(
            self.make_request(
                template_dev=None,
                template_prd=None,
                template="prd:prd-sta,spec:spec-standard",
                dry_run=True,
            )
        )
        self.assertEqual(prd_only["selected"]["prd"], "prd-standard@1.0")

        version_prefix = init.init(
            self.make_request(
                template_dev=None,
                template_prd=None,
                template="dev-standard@1,spec:spec-standard",
                dry_run=True,
            )
        )
        self.assertEqual(version_prefix["selected"]["dev"], "dev-standard@1.0")

    def test_unified_template_unknown_blocked(self) -> None:
        with self.assertRaises(Blocked) as blocked:
            init.init(
                self.make_request(
                    template_dev=None, template_prd=None, template="does-not-exist"
                )
            )
        self.assertTrue(str(blocked.exception).startswith("unknown_template"))


class TemplateSelectionTests(InitBase):
    """已有 schema.yaml：显式选择只增量更新 templates 段，未选择则完全不碰。"""

    SNAPSHOT_SCHEMA = (
        "# 项目级声明（手工维护）\n"
        "version: 1\n"
        "\n"
        "templates:\n"
        '  prd: "prd-standard@1.0"   # 已定\n'
        "  dev: null\n"
        "  test: null\n"
        "\n"
        "params:\n"
        "  BATCH_MAX_LOC: 900\n"
        "  # 自定义注记\n"
    )

    def write_schema(self, text: str) -> Path:
        """在项目骨架目录写入手工维护的 schema.yaml。

        Args:
            text: 文件全文。

        Returns:
            写好的文件路径。
        """
        self.project.mkdir(parents=True, exist_ok=True)
        path = self.project / init.SCHEMA_TARGET
        path.write_text(text, encoding="utf-8")
        return path

    def test_template_updates_existing_schema_without_force(self) -> None:
        path = self.write_schema(self.SNAPSHOT_SCHEMA)

        result = init.init(
            self.make_request(template_dev="dev-standard@1.0", template_prd=None)
        )

        actions = {item["name"]: item["action"] for item in result["configs"]}
        self.assertEqual(
            actions[init.SCHEMA_TARGET],
            "update_templates",
            "已有 schema 且显式选择模板时必须走增量更新",
        )
        expected = self.SNAPSHOT_SCHEMA.replace(
            "  dev: null", '  dev: "dev-standard@1.0"'
        ).replace(
            "  test: null\n", '  test: null\n  spec: "spec-standard@1.0"\n'
        )
        text = path.read_text(encoding="utf-8")
        self.assertEqual(text, expected, "只允许改动显式选择的 dev 行并补 spec，其余逐字节一致")
        self.assertIn(
            '  prd: "prd-standard@1.0"   # 已定',
            text,
            "未显式选择的键及其注记不得改动",
        )
        self.assertIn("  BATCH_MAX_LOC: 900", text, "params 段不得改动")
        self.assertIn("  # 自定义注记", text, "自定义注释不得丢")
        self.assertIsNotNone(result["backup"], "增量改动前必须先备份")

    def test_template_update_is_idempotent(self) -> None:
        path = self.write_schema(self.SNAPSHOT_SCHEMA)
        request = self.make_request(template_dev="dev-standard@1.0", template_prd=None)

        init.init(request)
        again = init.init(request)

        actions = {item["name"]: item["action"] for item in again["configs"]}
        self.assertEqual(actions[init.SCHEMA_TARGET], "keep")
        self.assertTrue(again["unchanged"], "同选择重跑必须幂等")
        self.assertIsNone(again["backup"])
        self.assertIn('dev: "dev-standard@1.0"', path.read_text(encoding="utf-8"))

    def test_existing_schema_without_selection_is_left_alone(self) -> None:
        path = self.write_schema(self.SNAPSHOT_SCHEMA)

        result = init.init(
            self.make_request(template_dev=None, template_prd=None, template=None)
        )

        actions = {item["name"]: item["action"] for item in result["configs"]}
        self.assertEqual(actions[init.SCHEMA_TARGET], "keep")
        self.assertIsNone(result["backup"])
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            self.SNAPSHOT_SCHEMA,
            "未显式选择模板时不得改动既有选择",
        )

    def test_missing_template_keys_are_appended_inside_block(self) -> None:
        path = self.write_schema(
            "version: 1\n"
            "\n"
            "templates:\n"
            '  prd: "prd-standard@1.0"\n'
            "\n"
            "params:\n"
            "  BATCH_MAX_FILES: 10\n"
        )

        init.init(self.make_request(template_dev="dev-standard@1.0", template_prd=None))

        text = path.read_text(encoding="utf-8")
        self.assertIn('  dev: "dev-standard@1.0"\n', text, "块内缺失的键必须补进块内")
        self.assertIn("  BATCH_MAX_FILES: 10", text, "块外内容不得改动")
        self.assertLess(text.index('dev: "dev-standard@1.0"'), text.index("params:"))
        self.assertIn('  prd: "prd-standard@1.0"', text, "已有键不得改动")

    def test_missing_templates_block_is_appended_for_selection(self) -> None:
        path = self.write_schema("version: 1\nparams:\n  BATCH_MAX_LOC: 900\n")

        result = init.init(
            self.make_request(template_dev="dev-standard@1.0", template_prd=None)
        )

        actions = {item["name"]: item["action"] for item in result["configs"]}
        self.assertEqual(
            actions[init.SCHEMA_TARGET],
            "update_templates",
            "缺 templates 块时必须补块，不能报选中却什么都不写",
        )
        text = path.read_text(encoding="utf-8")
        self.assertIn(
            'templates:\n  dev: "dev-standard@1.0"\n',
            text,
            "缺块时必须在文末补出 templates 段并写入显式选择",
        )
        self.assertTrue(
            text.startswith("version: 1\nparams:\n  BATCH_MAX_LOC: 900\n"),
            "块外内容逐字节保留",
        )
        self.assertIsNotNone(result["backup"], "补块改动前必须先备份")

        again = init.init(
            self.make_request(template_dev="dev-standard@1.0", template_prd=None)
        )

        self.assertTrue(again["unchanged"], "补块后同选择重跑必须幂等")
        self.assertEqual(path.read_text(encoding="utf-8"), text)

    def test_flow_style_schema_is_not_corrupted_by_appending(self) -> None:
        original = "{version: 1}\n"
        path = self.write_schema(original)

        with self.assertRaises(Blocked) as blocked:
            init.init(
                self.make_request(template_dev="dev-standard@1.0", template_prd=None)
            )

        self.assertIn(
            "schema_not_block_style",
            str(blocked.exception),
            "flow 风格顶层追加块会产生非法 YAML，必须报错而不是写出",
        )
        self.assertEqual(
            path.read_text(encoding="utf-8"),
            original,
            "报错时不得改动原文件",
        )


class InitTtyTests(InitBase):
    """TTY 选模板：候选只列一次，选择只拼进参数、不落盘流程状态。"""

    def test_template_prompt_lists_candidates_once(self) -> None:
        with self.assertRaises(DecisionRequired) as required:
            init.init(self.make_request(template_dev=None, template_prd=None, template=None))
        error = required.exception
        args = argparse.Namespace(
            operation="init",
            workspace=str(self.workspace),
            package=str(self.package),
            template=None,
            template_dev=None,
            template_prd=None,
        )
        output = TtyStream()

        patched = tty_guide.guide(
            error,
            args,
            stdin=TtyStream("prd-standard\ndev-standard\nspec-standard\n"),
            stdout=output,
        )

        self.assertIsNotNone(patched)
        assert patched is not None
        self.assertEqual(
            patched.template,
            [
                "prd:prd-standard@1.0",
                "dev:dev-standard@1.0",
                "spec:spec-standard@1.0",
            ],
        )
        prompt = output.getvalue()
        self.assertEqual(prompt.count("dev-standard@1.0"), 1)
        self.assertEqual(prompt.count("prd-standard@1.0"), 1)
        self.assertEqual(prompt.count("spec-standard@1.0"), 1)
        self.assertEqual(prompt.count("请选择"), 3)
        self.assertFalse(
            self.project.exists(), "引导层只补参数，不得写骨架或流程状态文件"
        )

        completed = init.init(
            self.make_request(
                template_dev=None, template_prd=None, template=patched.template
            )
        )
        self.assertEqual(completed["selected"]["dev"], "dev-standard@1.0")
        self.assertEqual(completed["selected"]["prd"], "prd-standard@1.0")
        self.assertEqual(completed["selected"]["spec"], "spec-standard@1.0")
        self.assertEqual(
            sorted(path.name for path in self.project.glob("*-flow-state.json")),
            [],
            "init 不得写 *-flow-state.json",
        )


if __name__ == "__main__":
    unittest.main()
