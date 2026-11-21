"""init 用例：基地检测、骨架生成、四配置播种、模板候选、幂等与 force 覆盖。

发布包用「真实 config 样例 + 模板库夹具 + 最小基地标记」构造；基地路径经
ZMCPZ_HARNESS_HOME 注入临时目录，绝不写真实主目录。验收用例：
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

import flow_state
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
    """在临时用户级根下造一个最小可识别的基地（VERSION + scripts/harness.py）。

    Args:
        home: 用户级根。

    Returns:
        基地目录。
    """
    base = home / installation.BASE_DIR_NAME
    (base / "scripts").mkdir(parents=True)
    (base / installation.VERSION_NAME).write_text("0.1.0\n", encoding="utf-8")
    harness = base / "scripts" / installation.HARNESS_MODULE
    harness.write_text("# 占位\n", encoding="utf-8")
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
            "template_dev": "backend",
            "template_prd": "prd-standard",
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
        self.assertIn('dev: "backend@2.0"', declaration)

        second = init.init(self.make_request())
        self.assertTrue(second["unchanged"], "二次 init 必须幂等")
        self.assertIsNone(second["backup"])

    def test_template_choice_written_as_name_at_version(self) -> None:
        result = init.init(self.make_request(template_dev="frontend@2.0"))

        self.assertEqual(result["selected"]["dev"], "frontend@2.0")
        declaration = (self.project / "schema.yaml").read_text(encoding="utf-8")
        self.assertIn('dev: "frontend@2.0"', declaration)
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
        self.assertEqual(len(result["candidates"]["dev"]), 2)
        self.assertEqual(result["candidates"]["test"], [])
        names = {item["name"] for item in result["candidates"]["dev"]}
        self.assertEqual(names, {"backend", "frontend"})
        self.assertEqual(
            set(result["candidates"]["prd"][0]),
            set(init.CANDIDATE_FIELDS) | {"path"},
        )

    def test_unknown_template_blocked(self) -> None:
        with self.assertRaises(Blocked) as blocked:
            init.init(self.make_request(template_dev="not-exist"))
        self.assertTrue(str(blocked.exception).startswith("unknown_template"))

    def test_ambiguous_template_blocked(self) -> None:
        # 同类别放两份 name/version 完全相同的模板，按名称选即产生歧义。
        duplicate = self.package / "templates" / "dev" / "backend-copy.md"
        source = self.package / "templates" / "dev" / "backend.md"
        duplicate.write_text(
            source.read_text(encoding="utf-8").replace(
                "version: 2.0", "version: 3.0", 1
            ),
            encoding="utf-8",
        )
        with self.assertRaises(Blocked) as blocked:
            init.init(self.make_request(template_dev="backend"))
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
            init.init(self.make_request(template_dev=None, template_prd=None))
        self.assertIn("template_selection_required", str(required.exception))
        self.assertIn("prd,dev", str(required.exception))
        self.assertIn("candidates", required.exception.data)
        self.assertFalse(self.project.exists(), "要求人工决定时不得落盘骨架")


class InitGuardTests(InitBase):
    """前置校验、dry-run、force 覆盖与写边界。"""

    def test_requires_installed_base(self) -> None:
        shutil.rmtree(self.base)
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

        self.assertTrue(result["unchanged"])
        self.assertEqual(
            declaration.read_text(encoding="utf-8"), "version: 1\n# 手工改动\n"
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
            "--template-dev", "backend", "--template-prd", "prd-standard"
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
        self.assertEqual(payload["data"]["missing"], ["prd", "dev"])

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
                "backend",
                "--template-prd",
                "prd-standard",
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
    """统一 --template 参数：跨类别模糊匹配与歧义保护。"""

    def test_unified_template_fuzzy_match(self) -> None:
        chosen = init.init(
            self.make_request(
                template_dev=None,
                template_prd=None,
                template="BACKEND,prd-standard",
            )
        )

        self.assertEqual(chosen["selected"]["dev"], "backend@2.0")
        self.assertEqual(chosen["selected"]["prd"], "prd-standard@1.0")
        self.assertIn('dev: "backend@2.0"', (self.project / "schema.yaml").read_text())

        prd_only = init.init(
            self.make_request(
                template_dev=None,
                template_prd=None,
                template="prd:prd-sta",
                dry_run=True,
            )
        )
        self.assertEqual(prd_only["selected"]["prd"], "prd-standard@1.0")

        version_prefix = init.init(
            self.make_request(
                template_dev=None,
                template_prd=None,
                template="frontend@2",
                dry_run=True,
            )
        )
        self.assertEqual(version_prefix["selected"]["dev"], "frontend@2.0")

    def test_unified_template_unknown_blocked(self) -> None:
        with self.assertRaises(Blocked) as blocked:
            init.init(
                self.make_request(
                    template_dev=None, template_prd=None, template="does-not-exist"
                )
            )
        self.assertTrue(str(blocked.exception).startswith("unknown_template"))


class InitTtyTests(InitBase):
    """TTY 选模板：候选只列一次，并把选择写入 flow-state。"""

    def test_template_prompt_lists_candidates_once(self) -> None:
        with self.assertRaises(DecisionRequired) as required:
            init.init(self.make_request(template_dev=None, template_prd=None))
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
            stdin=TtyStream("prd-standard\nbackend\n"),
            stdout=output,
        )

        self.assertIsNotNone(patched)
        assert patched is not None
        self.assertEqual(
            patched.template, ["prd:prd-standard@1.0", "dev:backend@2.0"]
        )
        prompt = output.getvalue()
        self.assertEqual(prompt.count("backend@2.0"), 1)
        self.assertEqual(prompt.count("prd-standard@1.0"), 1)
        self.assertEqual(prompt.count("请选择"), 2)
        project = self.workspace / init.PROJECT_DIR_NAME
        self.assertEqual(
            flow_state.read(self.workspace, "prd", doc_path=project),
            "prd-standard@1.0",
        )
        self.assertEqual(
            flow_state.read(self.workspace, "dev", doc_path=project),
            "backend@2.0",
        )

        completed = init.init(
            self.make_request(
                template_dev=None, template_prd=None, template=patched.template
            )
        )
        self.assertEqual(completed["selected"]["dev"], "backend@2.0")
        self.assertEqual(completed["selected"]["prd"], "prd-standard@1.0")


if __name__ == "__main__":
    unittest.main()
