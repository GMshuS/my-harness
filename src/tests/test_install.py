"""install 用例：三层落盘、多工具组装、归属清单、dry-run 与冲突保护。

发布包用「复制真实 agents/adapters/templates + 最小 scripts 占位」构造：
真实数据目录保证组装链路被真数据驱动，最小 scripts 不含旧版 `_vendor`
（运行依赖已改由 `.venv` 承载，见任务 F-5）。版本文件由用例自建以保持解耦。
基地与工具发现目录均通过 `ZMCPZ_HARNESS_HOME` 注入临时目录，绝不写真实主目录。
"""

from __future__ import annotations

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
import bootstrap
import installation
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
AGENT_COUNT = 7
VERSION_TEXT = "0.1.0"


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
    """三层落盘结果：基地内容、四工具成品、运行配置与归属清单。"""

    def test_install_writes_four_tool_agents_and_manifest(self) -> None:
        result = install_with(self.package)

        self.assertEqual(result["tools"], list(TOOLS))
        self.assertFalse(result["dryRun"])
        self.assertFalse(result["unchanged"])
        self.assertEqual(result["conflicts"], [])

        # 第二层：用户级基地。
        self.assertTrue((self.base / "VERSION").is_file())
        self.assertTrue((self.base / "agents" / "header-spec.yaml").is_file())
        manifest_path = self.base / "adapters" / "opencode" / "manifest.yaml"
        self.assertTrue(manifest_path.is_file())
        self.assertTrue((self.base / "scripts" / "harness.py").is_file())
        self.assertTrue((self.base / "templates").is_dir())
        self.assertFalse(
            (self.base / "runtime.local.json").exists(),
            "运行依赖已改由 .venv 承载，基地不再写 runtime.local.json",
        )

        # 第三层：四工具发现目录，各 7 份成品。
        declared = adapters.declared_agents(adapters.load_header_spec())
        self.assertEqual(len(declared), AGENT_COUNT)
        for tool in TOOLS:
            for agent in declared:
                self.assertTrue(
                    discovery_path(tool, agent, self.home).is_file(),
                    "缺少成品： " + tool + "/" + agent,
                )
        self.assertEqual(len(result["agents"]), AGENT_COUNT * len(TOOLS))

        # 归属清单。
        manifest = self.manifest()
        self.assertEqual(manifest["version"], VERSION_TEXT)
        self.assertEqual(manifest["tools"], list(TOOLS))
        self.assertEqual(sorted(manifest["assembly"]), sorted(TOOLS))
        self.assertEqual(len(manifest["assembly"]["codex"]), AGENT_COUNT)
        self.assertIn("scripts/harness.py", manifest["files"])
        self.assertNotIn("manifest.json", manifest["files"])

    def test_install_writes_base_package_without_caches(self) -> None:
        install_with(self.package)
        manifest = self.manifest()
        cached = [rel for rel in manifest["files"] if "__pycache__" in rel]
        self.assertEqual(cached, [], "基地不得带入缓存文件")
        self.assertNotIn("scripts/__pycache__/stale.pyc", manifest["files"])
        self.assertFalse((self.base / "scripts" / "__pycache__").exists())
        self.assertNotIn(
            "scripts/_vendor/keep.txt", manifest["files"], "旧版 _vendor 不得随包落盘"
        )

    def test_install_ignores_vendor_directory_in_package(self) -> None:
        package = build_package(self.root / "vendor-pkg", with_vendor=True)
        install_with(package, tools=("opencode",))
        manifest = self.manifest()
        self.assertNotIn("scripts/_vendor/keep.txt", manifest["files"])
        self.assertFalse((self.base / "scripts" / "_vendor").exists())

    def test_install_records_assembly_hashes(self) -> None:
        install_with(self.package)
        manifest = self.manifest()
        info = manifest["assembly"]["codex"]["dev-code"]
        path = Path(info["path"])
        self.assertTrue(path.is_file())
        self.assertEqual(sha(path.read_bytes()), info["hash"])
        base_file = self.base / "agents" / "dev-code.md"
        self.assertEqual(
            manifest["files"]["agents/dev-code.md"], sha(base_file.read_bytes())
        )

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


class InstallDryRunTests(InstallTestBase):
    """dry-run：只回计划清单，不写任何文件。"""

    def test_dry_run_reports_plan_and_writes_nothing(self) -> None:
        result = install_with(self.package, tools=("opencode",), dry_run=True)

        self.assertTrue(result["dryRun"])
        self.assertEqual(result["tools"], ["opencode"])
        self.assertIn("VERSION", result["files"]["write"])
        self.assertEqual(len(result["agents"]), AGENT_COUNT)
        self.assertIsNone(result["backup"])
        self.assertFalse(self.base.exists(), "dry-run 不得创建基地")
        self.assertFalse((self.home / ".opencode").exists(), "dry-run 不得写发现目录")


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
        target = discovery_path("opencode", "dev-code", self.home)
        original = target.read_text(encoding="utf-8")
        target.write_text(original + "\n人工补充\n", encoding="utf-8")

        with self.assertRaises(Blocked) as blocked:
            install_with(self.package, tools=("opencode",))
        self.assertTrue(str(blocked.exception).startswith("managed_conflict"))

        result = install_with(self.package, tools=("opencode",), force=True)
        self.assertFalse(result["unchanged"])
        self.assertEqual(target.read_text(encoding="utf-8"), original)

    def test_unowned_agent_file_is_not_taken_over(self) -> None:
        directory = self.home / ".opencode" / "agents"
        directory.mkdir(parents=True)
        target = discovery_path("opencode", "dev-code", self.home)
        target.write_text("用户自建内容\n", encoding="utf-8")

        with self.assertRaises(Blocked) as blocked:
            install_with(self.package, tools=("opencode",))
        self.assertTrue(str(blocked.exception).startswith("unowned_conflict"))
        self.assertEqual(target.read_text(encoding="utf-8"), "用户自建内容\n")
        self.assertFalse(self.base.exists(), "冲突阻断时不得落盘基地")

        install_with(self.package, tools=("opencode",), force=True)
        self.assertIn("name: dev-code", target.read_text(encoding="utf-8"))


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
    """命令层参数统一、摘要瘦身、vendor/runtime 清理与 agent 筛选。"""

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
            self.assertFalse((base / "scripts" / "_vendor").exists())
            self.assertNotIn("scripts/_vendor/keep.txt", result["files"]["write"])

    def test_summary_hides_file_list_without_verbose(self) -> None:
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
        self.assertGreater(counts["write"], 0)
        self.assertEqual(counts["write"], len(result["files"]["write"]))
        self.assertEqual(counts["unchanged"], len(result["files"]["unchanged"]))
        plain = render.human_summary("install", "passed", [], result)
        self.assertIn("文件：", plain)
        self.assertNotIn("写入 VERSION", plain, "非 verbose 摘要不得展开文件明细")
        verbose = render.human_summary("install", "passed", [], result, verbose=True)
        self.assertIn("写入 VERSION", verbose, "verbose 摘要必须展开文件明细")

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
        self.base = Path(tempfile.gettempdir()) / "zmcpz-install-venv-test"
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
            lambda _path: exists, create_venv, install, reexec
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
