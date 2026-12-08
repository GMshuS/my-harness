"""skill 部署用例：canonical + link 架构的组装、迁移、幂等、漂移、卸载与 doctor。

发布包用「复制真实 agents/adapters/templates/skills + 最小 scripts 占位」构造：
真实随包 skill 与 4 份 manifest 保证目录通路被真数据驱动。基地与发现目录经
ZMCPZ_HARNESS_HOME 注入临时目录，绝不写真实主目录。

架构：canonical 在 ~/.agents/skills/<name>/（harness 管理，唯一真相源）；
opencode/codebuddy/claude-code 用 link 指向 canonical；codex 为 canonical 模式直接读。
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
from common import dir_hash, is_link

try:
    import configuration
except ImportError:  # 内嵌 jsonschema/rpds 与当前解释器 ABI 不匹配
    configuration = None  # type: ignore[assignment]

SRC_DIR = Path(__file__).resolve().parents[1]
SKILLS_SRC = SRC_DIR / "skills"
PACKAGE_COPY_DIRS = ("agents", "adapters", "templates", "skills")
TOOLS = ("opencode", "codebuddy", "claude-code", "codex")
LINK_TOOLS = ("opencode", "codebuddy", "claude-code")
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


def unsupported_manifest() -> dict[str, Any]:
    """合成一份 supported:false 的 manifest（不依赖真实 codex，因其现已支持）。"""
    manifest = dict(adapters.load_manifest("opencode"))
    manifest["tool"] = "synthetic"
    manifest["skill_discovery"] = {
        "supported": False,
        "reason": "合成：不支持 skill",
    }
    return manifest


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

    @property
    def canonical_root(self) -> Path:
        """canonical skill 根目录。"""
        return self.home / ".agents" / "skills"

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

    def test_all_four_tools_support_skills(self) -> None:
        for tool in TOOLS:
            self.assertTrue(
                adapters.skill_supported(adapters.load_manifest(tool)),
                tool + " 应支持 skill（含 codex canonical 模式）",
            )

    def test_discovery_modes_are_declared(self) -> None:
        self.assertEqual(adapters.skill_discovery_mode(adapters.load_manifest("codex")), "canonical")
        for tool in LINK_TOOLS:
            self.assertEqual(
                adapters.skill_discovery_mode(adapters.load_manifest(tool)), "link", tool
            )

    def test_skill_discovery_dir_expands_home(self) -> None:
        manifest = adapters.load_manifest("opencode")
        home = Path("C:/test-home")
        result = adapters.skill_discovery_dir(manifest, "user", home)
        self.assertEqual(result, home / ".config" / "opencode" / "skills")

    def test_skill_discovery_dir_blocks_when_unsupported(self) -> None:
        with self.assertRaises(Exception):
            adapters.skill_discovery_dir(unsupported_manifest(), "user", Path("x"))

    def test_validate_skill_discovery_blocks_bad_shape(self) -> None:
        manifest = dict(adapters.load_manifest("opencode"))
        manifest["skill_discovery"] = {"supported": "yes"}
        from common import Blocked

        with self.assertRaises(Blocked):
            adapters.validate_manifest(manifest)

    def test_validate_skill_discovery_blocks_bad_mode(self) -> None:
        manifest = dict(adapters.load_manifest("opencode"))
        manifest["skill_discovery"] = {
            "supported": True,
            "mode": "bogus",
            "user": "~/.x/skills",
            "project": ".x/skills",
        }
        from common import Blocked

        with self.assertRaises(Blocked):
            adapters.validate_manifest(manifest)


class CommonLinkHelperTests(unittest.TestCase):
    """common 的 is_link / remove_link / create_link 助手。"""

    def test_create_and_remove_posix_symlink(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            root = Path(tmp)
            target = root / "canonical"
            target.mkdir()
            (target / "SKILL.md").write_text("x", encoding="utf-8")
            link = root / "tool" / "skill"
            if os.name == "nt":
                self.skipTest("POSIX symlink 分支仅在非 Windows 执行")
            import common

            common.create_link(link, target)
            self.assertTrue(is_link(link))
            self.assertTrue((link / "SKILL.md").is_file())
            common.remove_link(link)
            self.assertFalse(link.exists())
            self.assertTrue((target / "SKILL.md").is_file(), "remove_link 不得删目标")

    def test_windows_junction_detected_via_reparse_point(self) -> None:
        """mock Windows：st_file_attributes 置 reparse 位即判为 link。"""
        import common

        fake_stat = mock.Mock()
        fake_stat.st_file_attributes = common.REPARSE_POINT
        with mock.patch.object(common.os, "name", "nt"), mock.patch.object(
            Path, "is_symlink", return_value=False
        ), mock.patch.object(Path, "lstat", return_value=fake_stat):
            self.assertTrue(common.is_link(Path("C:/fake/junction")))


class AssembleSkillTests(SkillsBase):
    """assemble_skills / write_skills：canonical/link 计划与整目录复制。"""

    def test_assemble_skills_full_set_for_supported_tool(self) -> None:
        manifest = adapters.load_manifest("codex")
        products = assemble.assemble_skills(
            manifest, self.package / "skills", self.home, self.canonical_root
        )
        self.assertEqual([p["skill"] for p in products], SKILL_NAMES)
        for product in products:
            self.assertEqual(product["tool"], "codex")
            self.assertEqual(product["kind"], "canonical")
            self.assertTrue(str(product["path"]).startswith(str(self.canonical_root)))

    def test_assemble_skills_empty_for_unsupported_tool(self) -> None:
        products = assemble.assemble_skills(
            unsupported_manifest(), self.package / "skills", self.home
        )
        self.assertEqual(products, [])

    def test_assemble_skills_link_products_point_to_canonical(self) -> None:
        manifest = adapters.load_manifest("opencode")
        products = assemble.assemble_skills(
            manifest, self.package / "skills", self.home, self.canonical_root
        )
        for product in products:
            self.assertEqual(product["kind"], "link")
            self.assertEqual(Path(product["linkTo"]).parent, self.canonical_root)

    def test_write_skills_copies_references_dir_to_canonical(self) -> None:
        manifest = adapters.load_manifest("codex")
        products = assemble.assemble_skills(
            manifest, self.package / "skills", self.home, self.canonical_root
        )
        paths = assemble.write_skills(products)
        self.assertEqual(len(paths), len(SKILL_NAMES))
        for product in products:
            target = Path(product["path"])
            self.assertTrue((target / "SKILL.md").is_file())
            self.assertEqual(dir_hash(target), dir_hash(Path(product["source"])))
        lang_skill = self.canonical_root / "language-coding-standards"
        self.assertTrue((lang_skill / "references").is_dir())
        self.assertTrue((lang_skill / "references" / "python-coding-standards.md").is_file())

    def test_write_skills_dry_run_writes_nothing(self) -> None:
        manifest = adapters.load_manifest("codex")
        products = assemble.assemble_skills(
            manifest, self.package / "skills", self.home, self.canonical_root
        )
        assemble.write_skills(products, dry_run=True)
        for product in products:
            self.assertFalse(Path(product["path"]).exists())


class InstallSkillTests(SkillsBase):
    """install：canonical 落地一次、link 工具建链、四工具全支持、幂等。"""

    def test_install_deploys_all_four_tools_with_canonical_and_links(self) -> None:
        result = self.install()
        self.assertEqual(result["skillsSkipped"], [])
        skills = result["skills"]
        # canonical（codex）+ 3 个 link 工具，每种 SKILL_NAMES 个。
        self.assertEqual(len(skills), len(SKILL_NAMES) * (1 + len(LINK_TOOLS)))

        manifest_doc = self.manifest()
        skills_assembly = manifest_doc.get("skillsAssembly") or {}
        canonical = skills_assembly.get("_canonical")
        self.assertIsNotNone(canonical)
        self.assertEqual(Path(canonical["path"]), self.canonical_root)
        # canonical 真实目录落地一次，含 references。
        for skill in SKILL_NAMES:
            target = self.canonical_root / skill
            self.assertTrue(target.is_dir(), "缺少 canonical skill：" + skill)
            self.assertTrue((target / "SKILL.md").is_file())
            self.assertEqual(
                dir_hash(target), dir_hash(self.package / "skills" / skill)
            )
        # 三个 link 工具各自建链指向 canonical。
        for tool in LINK_TOOLS:
            self.assertIn(tool, skills_assembly)
            for skill in SKILL_NAMES:
                link = self.skill_dir(tool, skill)
                self.assertTrue(is_link(link), "应为 link：" + tool + "/" + skill)
                self.assertEqual(link.resolve(), self.canonical_root / skill)
                self.assertEqual(skills_assembly[tool][skill]["kind"], "link")

    def test_install_skills_idempotent(self) -> None:
        self.install()
        second = self.install()
        self.assertTrue(second["unchanged"])
        self.assertTrue(all(not item["changed"] for item in second["skills"]))

    def test_hash_issues_detects_canonical_skill_drift(self) -> None:
        self.install()
        target = self.canonical_root / "build-verify"
        (target / "SKILL.md").write_text("tampered\n", encoding="utf-8")
        issues = installation.hash_issues(self.base, self.manifest())
        labels = {issue["label"] for issue in issues}
        self.assertIn("codex/build-verify", labels)

    def test_hash_issues_ignores_canonical_reserved_key(self) -> None:
        self.install()
        issues = installation.hash_issues(self.base, self.manifest())
        self.assertFalse(any("_canonical" in issue["label"] for issue in issues))

    def test_dry_run_does_not_write_skill_dirs(self) -> None:
        result = installation.install(
            installation.InstallRequest(
                package=self.package, tools=TOOLS, dry_run=True
            )
        )
        self.assertTrue(result["dryRun"])
        self.assertFalse(self.canonical_root.exists())
        self.assertFalse(self.skill_dir("opencode", SKILL_NAMES[0]).exists())
        self.assertFalse((self.base / installation.MANIFEST_NAME).exists())


class UninstallSkillTests(SkillsBase):
    """uninstall：只删 link，canonical 延迟到最后引用卸载，保留人工改动。"""

    def test_uninstall_removes_links_but_keeps_canonical(self) -> None:
        self.install()
        summary = installation.uninstall(
            installation.UninstallRequest(tools=("opencode",))
        )
        self.assertTrue(any("opencode" in item for item in summary["removed"]["skills"]))
        for skill in SKILL_NAMES:
            self.assertFalse(self.skill_dir("opencode", skill).exists())
            # canonical 与其它工具的 link 仍在。
            self.assertTrue((self.canonical_root / skill).is_dir())
            self.assertTrue(self.skill_dir("codebuddy", skill).exists())
        manifest_doc = self.manifest()
        self.assertNotIn("opencode", manifest_doc.get("skillsAssembly") or {})
        self.assertIn("codebuddy", manifest_doc["skillsAssembly"])

    def test_uninstall_removes_canonical_when_last_tool_leaves(self) -> None:
        self.install()
        installation.uninstall(installation.UninstallRequest(tools=LINK_TOOLS))
        # 仅 codex（canonical）剩余，canonical 必须保留。
        self.assertTrue((self.canonical_root / SKILL_NAMES[0]).is_dir())
        summary = installation.uninstall(installation.UninstallRequest(tools=("codex",)))
        self.assertEqual(len(summary["removed"]["canonical"]), len(SKILL_NAMES))
        # 各 canonical 子目录被清理；根目录本身保留（可能有 openspec 等其它 skill）。
        for skill in SKILL_NAMES:
            self.assertFalse((self.canonical_root / skill).exists())

    def test_uninstall_preserves_tampered_canonical(self) -> None:
        self.install()
        target = self.canonical_root / "build-verify"
        (target / "SKILL.md").write_text("manual edit\n", encoding="utf-8")
        installation.uninstall(installation.UninstallRequest(tools=TOOLS))
        self.assertTrue(target.is_dir(), "人工改动的 canonical 目录必须保留")


class OrphanTakeoverTests(SkillsBase):
    """无归属残留 skill 目录的接管与安全边界。"""

    def _seed_orphans(self, *, damage_canonical: bool) -> None:
        for skill in SKILL_NAMES:
            target = self.skill_dir("codebuddy", skill)
            target.parent.mkdir(parents=True, exist_ok=True)
            if target.exists():
                shutil.rmtree(target)
            shutil.copytree(self.package / "skills" / skill, target)  # 字节一致
        canonical = self.canonical_root / "language-coding-standards"
        canonical.parent.mkdir(parents=True, exist_ok=True)
        if canonical.exists():
            shutil.rmtree(canonical)
        if damage_canonical:
            canonical.mkdir()
            (canonical / "references").mkdir()  # 无 SKILL.md 的损坏空壳
        else:
            shutil.copytree(
                self.package / "skills" / "language-coding-standards", canonical
            )

    def test_install_adopts_identical_link_orphans(self) -> None:
        self._seed_orphans(damage_canonical=True)
        result = self.install()  # 不应抛 Blocked
        self.assertEqual(result["skillsSkipped"], [])
        for skill in SKILL_NAMES:
            link = self.skill_dir("codebuddy", skill)
            self.assertTrue(is_link(link))
            self.assertEqual(link.resolve(), self.canonical_root / skill)
        self.assertTrue(
            (self.canonical_root / "language-coding-standards" / "SKILL.md").is_file(),
            "损坏空壳应从发布源重建",
        )

    def test_install_preserves_modified_unowned_dir(self) -> None:
        """link 位置有 SKILL.md 但内容被改的无归属目录 → 仍报冲突，不静默覆盖。"""
        self._seed_orphans(damage_canonical=False)
        target = self.skill_dir("codebuddy", "build-verify")
        (target / "SKILL.md").write_text("人工改动\n", encoding="utf-8")
        with self.assertRaises(Exception):
            self.install()
        self.assertIn("人工改动", (target / "SKILL.md").read_text(encoding="utf-8"))


class LegacyManifestMigrationTests(SkillsBase):
    """旧格式 manifest（无 kind / 无 _canonical）的卸载兼容。"""

    def _seed_legacy_install(self) -> None:
        """手工构造旧版安装现场：link 工具目录下整目录复制的真实副本 + 无 kind manifest。"""
        from common import save, sha

        # 旧格式清单需含至少一个 agent 成品，否则 uninstall 视为未安装而阻断。
        agent_path = adapters.discovery_dir(
            adapters.load_manifest("opencode"), "user", self.home
        ) / "dev-flow-code.md"
        agent_path.parent.mkdir(parents=True, exist_ok=True)
        agent_path.write_text("# legacy agent\n", encoding="utf-8")
        doc: dict[str, Any] = {
            "version": VERSION_TEXT,
            "tools": list(LINK_TOOLS),
            "assembly": {
                "opencode": {
                    "dev-flow-code": {
                        "path": str(agent_path),
                        "hash": sha(agent_path.read_bytes()),
                    }
                }
            },
            "installedAt": "2026-01-01T00:00:00+00:00",
        }
        skills_assembly: dict[str, Any] = {}
        for tool in LINK_TOOLS:
            discovery = adapters.skill_discovery_dir(
                adapters.load_manifest(tool), "user", self.home
            )
            entries: dict[str, Any] = {}
            for skill in SKILL_NAMES:
                target = discovery / skill
                if target.exists():
                    shutil.rmtree(target)
                shutil.copytree(self.package / "skills" / skill, target)
                entries[skill] = {
                    "path": str(target),
                    "hash": dir_hash(self.package / "skills" / skill),
                }
            skills_assembly[tool] = entries  # 无 kind、无 linkTo、无 _canonical
        doc["skillsAssembly"] = skills_assembly
        save(self.base / installation.MANIFEST_NAME, doc)

    def test_uninstall_removes_legacy_real_copies(self) -> None:
        self._seed_legacy_install()
        summary = installation.uninstall(
            installation.UninstallRequest(tools=LINK_TOOLS)
        )
        for tool in LINK_TOOLS:
            for skill in SKILL_NAMES:
                self.assertFalse(
                    self.skill_dir(tool, skill).exists(),
                    "旧格式真实副本必须被卸载：" + tool + "/" + skill,
                )
        self.assertTrue(summary["removed"]["skills"])

    def test_legacy_uninstall_then_fresh_install(self) -> None:
        """卸载旧格式现场后，新版 install 不得再报 unowned_conflict。"""
        self._seed_legacy_install()
        installation.uninstall(installation.UninstallRequest(tools=LINK_TOOLS))
        result = self.install()  # 不应抛 Blocked
        self.assertEqual(result["skillsSkipped"], [])
        for skill in SKILL_NAMES:
            self.assertTrue((self.canonical_root / skill).is_dir())


@unittest.skipUnless(configuration is not None, "configuration 依赖不可用")
class DoctorSkillTests(SkillsBase):
    """doctor：SKILL.md 结构自检 + link 指向校验。"""

    def test_doctor_reports_unparsable_skill(self) -> None:
        self.install()
        (self.canonical_root / "build-verify" / "SKILL.md").unlink()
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
            "删除 canonical SKILL.md 后 doctor 应报 unparsable_skill_file",
        )

    def test_doctor_reports_broken_link(self) -> None:
        self.install()
        link = self.skill_dir("opencode", "build-verify")
        if is_link(link):
            import common

            common.remove_link(link)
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
        self.assertTrue(
            any("skill_link_broken" in issue for issue in report["issues"]),
            "link 缺失后 doctor 应报 skill_link_broken",
        )


if __name__ == "__main__":
    unittest.main()
