"""skill 部署用例：目录型成品的组装、整目录落盘、归属登记、幂等、漂移、卸载与 doctor。

发布包用「复制真实 agents/adapters/templates/skills + 最小 scripts 占位」构造：
真实 9 个 skill 与 4 份 manifest 保证目录通路被真数据驱动。基地与发现目录经
ZMCPZ_HARNESS_HOME 注入临时目录，绝不写真实主目录。
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import _bootstrap  # noqa: F401  路径注入（scripts）

import adapters
import assemble
import installation
from common import dir_hash

try:
    import configuration
except ImportError:  # 内嵌 jsonschema/rpds 与当前解释器 ABI 不匹配
    configuration = None  # type: ignore[assignment]

SRC_DIR = Path(__file__).resolve().parents[1]
SKILLS_SRC = SRC_DIR / "skills"
PACKAGE_COPY_DIRS = ("agents", "adapters", "templates", "skills")
TOOLS = ("opencode", "codebuddy", "claude-code", "codex")
SUPPORTED_TOOLS = ("opencode", "codebuddy", "claude-code")
SKILL_NAMES = sorted(
    path.name
    for path in SKILLS_SRC.iterdir()
    if path.is_dir() and (path / "SKILL.md").is_file()
)
VERSION_TEXT = "0.1.0"


def build_package(root: Path) -> Path:
    """构造含 skills 的结构完整发布包。

    Args:
        root: 临时根目录。

    Returns:
        发布包根目录。
    """
    package = root / "package"
    for name in PACKAGE_COPY_DIRS:
        shutil.copytree(SRC_DIR / name, package / name)
    scripts = package / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "harness.py").write_text("# 占位入口\n", encoding="utf-8")
    (package / "VERSION").write_text(VERSION_TEXT + "\n", encoding="utf-8")
    return package


class SkillsBase(unittest.TestCase):
    """skill 用例基类：临时用户级根 + 含 skills 的发布包。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.package = build_package(self.root)
        patcher = mock.patch.dict(
            os.environ, {installation.HOME_ENV: str(self.home)}, clear=False
        )
        patcher.start()
        self.addCleanup(patcher.stop)

    @property
    def base(self) -> Path:
        """基地目录路径。"""
        return self.home / installation.BASE_DIR_NAME

    def manifest(self) -> dict[str, Any]:
        """读取基地归属清单。"""
        return json.loads(
            (self.base / installation.MANIFEST_NAME).read_text(encoding="utf-8")
        )

    def skill_dir(self, tool: str, skill: str) -> Path:
        """按 manifest 声明解析某工具下某 skill 的目标目录。"""
        manifest = adapters.load_manifest(tool)
        return adapters.skill_discovery_dir(manifest, "user", self.home) / skill

    def install(self, tools: Any = TOOLS) -> dict[str, Any]:
        """执行安装。"""
        return installation.install(
            installation.InstallRequest(package=self.package, tools=tools)
        )


class ManifestSkillDiscoveryTests(unittest.TestCase):
    """manifest 的 skill_discovery 声明与解析。"""

    def test_each_manifest_declares_skill_discovery(self) -> None:
        for tool in TOOLS:
            manifest = adapters.load_manifest(tool)
            self.assertIn("skill_discovery", manifest, tool + " 必须声明 skill_discovery")
            declared = manifest["skill_discovery"]
            self.assertIsInstance(declared.get("supported"), bool, tool)

    def test_support_flags_match_expectation(self) -> None:
        for tool in SUPPORTED_TOOLS:
            self.assertTrue(
                adapters.skill_supported(adapters.load_manifest(tool)),
                tool + " 应支持 skill",
            )
        self.assertFalse(
            adapters.skill_supported(adapters.load_manifest("codex")),
            "codex 不支持 skill",
        )

    def test_skill_discovery_dir_expands_home(self) -> None:
        manifest = adapters.load_manifest("opencode")
        home = Path("C:/test-home")
        result = adapters.skill_discovery_dir(manifest, "user", home)
        self.assertEqual(result, home / ".config" / "opencode" / "skills")

    def test_skill_discovery_dir_blocks_when_unsupported(self) -> None:
        with self.assertRaises(Exception):
            adapters.skill_discovery_dir(adapters.load_manifest("codex"), "user", Path("x"))

    def test_validate_skill_discovery_blocks_bad_shape(self) -> None:
        manifest = dict(adapters.load_manifest("opencode"))
        manifest["skill_discovery"] = {"supported": "yes"}
        from common import Blocked

        with self.assertRaises(Blocked):
            adapters.validate_manifest(manifest)


class AssembleSkillTests(SkillsBase):
    """assemble_skills / write_skills：目录计划与整目录复制。"""

    def test_assemble_skills_full_set_for_supported_tool(self) -> None:
        manifest = adapters.load_manifest("opencode")
        products = assemble.assemble_skills(manifest, self.package / "skills", self.home)
        self.assertEqual([p["skill"] for p in products], SKILL_NAMES)
        for product in products:
            self.assertEqual(product["tool"], "opencode")
            self.assertTrue(str(product["path"]).startswith(str(self.home)))

    def test_assemble_skills_empty_for_unsupported_tool(self) -> None:
        manifest = adapters.load_manifest("codex")
        products = assemble.assemble_skills(manifest, self.package / "skills", self.home)
        self.assertEqual(products, [])

    def test_write_skills_copies_references_dir(self) -> None:
        manifest = adapters.load_manifest("opencode")
        products = assemble.assemble_skills(manifest, self.package / "skills", self.home)
        paths = assemble.write_skills(products)
        self.assertEqual(len(paths), len(SKILL_NAMES))
        for product in products:
            target = Path(product["path"])
            self.assertTrue((target / "SKILL.md").is_file())
            self.assertEqual(dir_hash(target), dir_hash(Path(product["source"])))
        # 带 references/ 的 skill 必须整目录复制，而非只拷 SKILL.md。
        python_skill = self.skill_dir("opencode", "python-coding-standards")
        self.assertTrue((python_skill / "references").is_dir())

    def test_write_skills_dry_run_writes_nothing(self) -> None:
        manifest = adapters.load_manifest("opencode")
        products = assemble.assemble_skills(manifest, self.package / "skills", self.home)
        assemble.write_skills(products, dry_run=True)
        for product in products:
            self.assertFalse(Path(product["path"]).exists())


class InstallSkillTests(SkillsBase):
    """install：三工具部署 skill、codex 跳过、归属登记与幂等。"""

    def test_install_deploys_three_tools_and_skips_codex(self) -> None:
        result = self.install()
        report = {item["tool"]: item for item in result["skillsSkipped"]}
        self.assertIn("codex", report)
        self.assertEqual(report["codex"]["reason"], "unsupported")

        self.assertEqual(len(result["skills"]), len(SKILL_NAMES) * len(SUPPORTED_TOOLS))
        manifest = self.manifest()
        skills_assembly = manifest.get("skillsAssembly") or {}
        self.assertEqual(sorted(skills_assembly), sorted(SUPPORTED_TOOLS))
        for tool in SUPPORTED_TOOLS:
            self.assertEqual(sorted(skills_assembly[tool]), SKILL_NAMES)
            for skill in SKILL_NAMES:
                target = self.skill_dir(tool, skill)
                self.assertTrue(target.is_dir(), "缺少 skill 目录：" + tool + "/" + skill)
                self.assertTrue((target / "SKILL.md").is_file())
                self.assertEqual(
                    skills_assembly[tool][skill]["hash"],
                    dir_hash(self.package / "skills" / skill),
                )

    def test_install_skills_idempotent(self) -> None:
        self.install()
        second = self.install()
        self.assertTrue(second["unchanged"])
        self.assertTrue(all(not item["changed"] for item in second["skills"]))

    def test_hash_issues_detects_skill_drift(self) -> None:
        self.install()
        target = self.skill_dir("opencode", "build-verify")
        (target / "SKILL.md").write_text("tampered\n", encoding="utf-8")
        issues = installation.hash_issues(self.base, self.manifest())
        labels = {issue["label"] for issue in issues}
        self.assertIn("opencode/build-verify", labels)

    def test_dry_run_does_not_write_skill_dirs(self) -> None:
        result = installation.install(
            installation.InstallRequest(
                package=self.package, tools=TOOLS, dry_run=True
            )
        )
        self.assertTrue(result["dryRun"])
        self.assertFalse(self.skill_dir("opencode", SKILL_NAMES[0]).exists())
        self.assertFalse((self.base / installation.MANIFEST_NAME).exists())


class UninstallSkillTests(SkillsBase):
    """uninstall：删除 skill 目录并清理归属，保留人工改动。"""

    def test_uninstall_removes_skill_dirs(self) -> None:
        self.install()
        summary = installation.uninstall(
            installation.UninstallRequest(tools=("opencode",))
        )
        self.assertTrue(any("opencode" in item for item in summary["removed"]["skills"]))
        for skill in SKILL_NAMES:
            self.assertFalse(self.skill_dir("opencode", skill).exists())
        manifest = self.manifest()
        self.assertNotIn("opencode", manifest.get("skillsAssembly") or {})
        self.assertIn("codebuddy", manifest["skillsAssembly"])

    def test_uninstall_preserves_tampered_skill(self) -> None:
        self.install()
        target = self.skill_dir("codebuddy", "build-verify")
        (target / "SKILL.md").write_text("manual edit\n", encoding="utf-8")
        summary = installation.uninstall(
            installation.UninstallRequest(tools=("codebuddy",))
        )
        preserved = [item for item in summary["skills"] if item["status"] == "preserve"]
        self.assertTrue(any(item["skill"] == "build-verify" for item in preserved))
        self.assertTrue(target.exists(), "人工改动的 skill 目录必须保留")


@unittest.skipUnless(configuration is not None, "configuration 依赖不可用")
class DoctorSkillTests(SkillsBase):
    """doctor：SKILL.md 结构自检。"""

    def test_doctor_reports_unparsable_skill(self) -> None:
        self.install()
        target = self.skill_dir("opencode", "build-verify")
        (target / "SKILL.md").unlink()
        import bootstrap

        bootstrap.venv_dir(self.base).mkdir(parents=True, exist_ok=True)
        workspace = self.root / "workspace"
        project = workspace / configuration.PROJECT_DIR_NAME
        project.mkdir(parents=True)
        kb_dir = self.root / "kb"
        kb_dir.mkdir()
        (kb_dir / "INDEX.md").write_text("# 知识库\n", encoding="utf-8")
        config = (
            "version: 1\n"
            "knowledgeSources:\n"
            "  - id: k1\n"
            f"    localPath: {kb_dir.as_posix()}\n"
            "    entry: INDEX.md\n"
            "    version: 1\n"
        )
        (project / configuration.CONFIG_NAME).write_text(config, encoding="utf-8")
        report = configuration.doctor(workspace, base=self.base)
        issues = report["issues"]
        self.assertTrue(
            any("unparsable_skill_file" in issue for issue in issues),
            "删除 SKILL.md 后 doctor 应报 unparsable_skill_file",
        )


if __name__ == "__main__":
    unittest.main()
