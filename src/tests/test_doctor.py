"""doctor / config resolve 用例：只读检查、issue 分类、退出码 0/2 与命令接线。

内嵌 jsonschema 依赖链含编译扩展（rpds 为 cp312 产物），ABI 不匹配的解释器
无法导入 configuration，此时整个文件按跳过处理；权威运行解释器为 CPython 3.12。
基地与发现目录经 ZMCPZ_HARNESS_HOME 注入临时目录，绝不写真实主目录。
验收用例：test_doctor_blocks_on_manifest_hash_mismatch_exit_2。
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import textwrap
import unittest
from pathlib import Path
from typing import Any
from unittest import mock

import _bootstrap  # noqa: F401  路径注入（scripts）

import bootstrap
import installation
from common import sha

try:
    import configuration
except ImportError:  # 内嵌 jsonschema / rpds 与当前解释器 ABI 不匹配
    configuration = None  # type: ignore[assignment]

VENDOR_READY = configuration is not None
SKIP_REASON = "内嵌 jsonschema/rpds 与当前解释器 ABI 不匹配，请在 CPython 3.12 下运行本文件"

SRC_DIR = Path(__file__).resolve().parents[1]
HARNESS_PY = SRC_DIR / "scripts" / "harness.py"
PACKAGE_COPY_DIRS = ("agents", "adapters", "templates")
TOOLS = ("opencode", "codex")


def build_package(root: Path) -> Path:
    """构造结构完整的发布包。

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
    (package / "VERSION").write_text("0.1.0\n", encoding="utf-8")
    return package


@unittest.skipUnless(VENDOR_READY, SKIP_REASON)
class DoctorBase(unittest.TestCase):
    """doctor 用例基类：已装基地 + 合法配置 + 存在的来源目录。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.root = Path(self.temp.name)
        self.home = self.root / "home"
        self.home.mkdir()
        self.workspace = self.root / "workspace"
        self.workspace.mkdir()
        self.package = build_package(self.root)
        patcher = mock.patch.dict(
            os.environ, {installation.HOME_ENV: str(self.home)}, clear=False
        )
        patcher.start()
        self.addCleanup(patcher.stop)
        installation.install(
            installation.InstallRequest(package=self.package, tools=TOOLS)
        )
        # 运行依赖已迁到基地 .venv（F-5）；doctor 的布局校验改为探测该目录。
        import bootstrap  # 延迟导入：纯标准库

        bootstrap.venv_dir(self.base).mkdir(parents=True, exist_ok=True)
        self.kb_dir = self.root / "kb"
        self.kb_dir.mkdir()
        self.write_config()

    @property
    def base(self) -> Path:
        """基地目录。"""
        return self.home / installation.BASE_DIR_NAME

    def write_config(self, local_path: str | None = "") -> None:
        """写入一份知识来源配置。

        Args:
            local_path: 写入的 ``localPath``；``None`` 表示不声明该字段（由
                config link 补齐），空串表示使用默认可达目录。
        """
        project = self.workspace / configuration.PROJECT_DIR_NAME
        project.mkdir(parents=True, exist_ok=True)
        (self.kb_dir / "INDEX.md").write_text("# 知识库\n", encoding="utf-8")
        if local_path is None:
            location = ""
        else:
            location = local_path or str(self.kb_dir.as_posix())
            location = f"    localPath: {location}\n"
        config = (
            "version: 1\n"
            "knowledgeSources:\n"
            "  - id: k1\n"
            f"{location}"
            "    entry: INDEX.md\n"
            "    version: 1\n"
        )
        (project / configuration.CONFIG_NAME).write_text(config, encoding="utf-8")

    def run_doctor(self) -> dict[str, Any]:
        """直接调用 configuration.doctor（注入临时基地）。

        Returns:
            doctor 报告字典。
        """
        return configuration.doctor(self.workspace, base=self.base)

    def run_cli(
        self, operation: str, *arguments: str
    ) -> subprocess.CompletedProcess[str]:
        """经 harness 运行命令，注入临时用户级根。

        Args:
            operation: 操作名。
            arguments: 其余参数。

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
                operation,
                *arguments,
                "--workspace",
                str(self.workspace),
            ],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
        )


@unittest.skipUnless(VENDOR_READY, SKIP_REASON)
class DoctorCleanTests(DoctorBase):
    """无问题安装：doctor 全通过、readonly、hostRuntimeVerified 恒 false。"""

    def test_doctor_clean_reports_no_issues(self) -> None:
        report = self.run_doctor()

        self.assertEqual(report["issues"], [])
        self.assertEqual(report["warnings"], [], "无嵌套成品时不得产生告警")
        self.assertFalse(report["hostRuntimeVerified"])
        self.assertEqual(report["base"], str(self.base))
        self.assertIn("configDigest", report)
        self.assertEqual(report["effectiveParams"]["BATCH_MAX_LOC"], 1500)

    def test_doctor_is_read_only(self) -> None:
        before = sorted(
            str(path.relative_to(self.root))
            for path in self.root.rglob("*")
            if path.is_file()
        )

        self.run_doctor()

        after = sorted(
            str(path.relative_to(self.root))
            for path in self.root.rglob("*")
            if path.is_file()
        )
        self.assertEqual(after, before, "doctor 是只读命令，不得新增或删除文件")

    def test_doctor_command_exit_0(self) -> None:
        completed = self.run_cli("doctor")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["operation"], "doctor")
        self.assertEqual(payload["status"], "passed")
        self.assertEqual(payload["data"]["issues"], [])


@unittest.skipUnless(VENDOR_READY, SKIP_REASON)
class DoctorIssueTests(DoctorBase):
    """问题分类：哈希不符、版本、目录缺失、成品损坏、来源路径、清单缺失。"""

    def test_doctor_blocks_on_manifest_hash_mismatch_exit_2(self) -> None:
        manifest = json.loads(
            (self.base / installation.MANIFEST_NAME).read_text(encoding="utf-8")
        )
        managed = Path(manifest["assembly"]["codex"]["dev-flow-code"]["path"])
        original = managed.read_text(encoding="utf-8")
        managed.write_text(original + "\n人工改动\n", encoding="utf-8")

        report = self.run_doctor()

        self.assertTrue(
            any(item.startswith("manifest_hash_mismatch") for item in report["issues"]),
            "归属文件哈希变化必须产生 manifest_hash_mismatch issue",
        )
        completed = self.run_cli("doctor")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["status"], "blocked")
        self.assertTrue(
            any(
                item.startswith("manifest_hash_mismatch")
                for item in payload["data"]["issues"]
            )
        )

    def test_doctor_reports_missing_venv(self) -> None:
        shutil.rmtree(bootstrap.venv_dir(self.base))

        issues = self.run_doctor()["issues"]

        self.assertTrue(any(item.startswith("missing_venv") for item in issues))
        self.assertFalse(
            any(item.startswith("missing_scripts_dir") for item in issues),
            "基地不再保存脚本副本，检查项已替换为 missing_venv",
        )
        self.assertFalse(
            any(item.startswith("version_mismatch") for item in issues),
            "基地不再保存 VERSION，版本一致性检查项已删除",
        )

    def test_doctor_reports_unparsable_agent_file(self) -> None:
        manifest = json.loads(
            (self.base / installation.MANIFEST_NAME).read_text(encoding="utf-8")
        )
        path = Path(manifest["assembly"]["codex"]["dev-flow-code"]["path"])
        path.write_text("this is not valid toml = = =", encoding="utf-8")

        issues = self.run_doctor()["issues"]

        self.assertTrue(
            any(item.startswith("unparsable_agent_file") for item in issues)
        )

    def test_doctor_reports_missing_source_path(self) -> None:
        shutil.rmtree(self.kb_dir)

        issues = self.run_doctor()["issues"]

        self.assertTrue(any(item.startswith("missing_source_path") for item in issues))

    def test_doctor_reports_missing_local_path(self) -> None:
        self.write_config(local_path=None)

        issues = self.run_doctor()["issues"]

        self.assertTrue(any(item.startswith("missing_local_path") for item in issues))
        self.assertFalse(
            any(item.startswith("missing_source_path") for item in issues),
            "未声明本机路径时只报 missing_local_path，不误报目录不可达",
        )

    def test_doctor_reports_missing_entry(self) -> None:
        (self.kb_dir / "INDEX.md").unlink()

        issues = self.run_doctor()["issues"]

        self.assertTrue(any(item.startswith("missing_entry") for item in issues))

    def test_doctor_reports_nested_agent_warning_without_blocking(self) -> None:
        import adapters  # 延迟导入：发现目录口径来自 manifest

        directory = adapters.discovery_dir(
            adapters.load_manifest("opencode"), "user", self.home
        )
        nested = directory / "explore" / "templates" / "backend.md"
        nested.parent.mkdir(parents=True, exist_ok=True)
        nested.write_text("---\ndescription: nested\n---\n正文\n", encoding="utf-8")
        manifest_path = self.base / installation.MANIFEST_NAME
        manifest = json.loads(manifest_path.read_text(encoding="utf-8"))
        manifest["assembly"]["opencode"]["explore/templates/backend"] = {
            "path": str(nested),
            "hash": sha(nested.read_bytes()),
        }
        manifest_path.write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

        report = self.run_doctor()

        self.assertEqual(report["issues"], [], "嵌套路径只告警，不阻断")
        self.assertTrue(
            any(item.startswith("nested_agent_path") for item in report["warnings"])
        )
        completed = self.run_cli("doctor")
        self.assertEqual(completed.returncode, 0, completed.stderr)

    def test_doctor_reports_missing_installation_manifest(self) -> None:
        (self.base / installation.MANIFEST_NAME).unlink()

        issues = self.run_doctor()["issues"]

        self.assertTrue(
            any(item.startswith("missing_installation_manifest") for item in issues)
        )

    def test_knowledge_version_mismatch_helper(self) -> None:
        declared = {
            "knowledgeSources": [
                {"id": "k1", "localPath": "x", "entry": "INDEX.md", "version": 1}
            ]
        }
        merged = {
            "knowledgeSources": [
                {"id": "k1", "localPath": "x", "entry": "INDEX.md", "version": 2}
            ]
        }
        self.assertEqual(
            configuration.knowledge_version_issues(declared, merged),
            ["kb_version_mismatch: k1"],
        )


@unittest.skipUnless(VENDOR_READY, SKIP_REASON)
class ConfigResolveTests(DoctorBase):
    """config resolve：只读解析、退出码 0/2、字段口径。"""

    def test_config_resolve_returns_four_keys(self) -> None:
        resolved = configuration.resolve(self.workspace)

        self.assertEqual(
            set(resolved),
            {"config", "effectiveParams", "fieldSources", "configDigest"},
        )

    def test_config_resolve_command_exit_0(self) -> None:
        completed = self.run_cli("config", "resolve")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["operation"], "config")
        self.assertEqual(payload["status"], "passed")
        self.assertIn("configDigest", payload["data"])

    def test_config_resolve_without_config_exit_2(self) -> None:
        shutil.rmtree(self.workspace / configuration.PROJECT_DIR_NAME)

        completed = self.run_cli("config", "resolve")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertTrue(payload["reasonCodes"][0].startswith("missing_config"))

    def test_config_resolve_rejects_unknown_suboperation_exit_2(self) -> None:
        completed = self.run_cli("config", "apply")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertTrue(
            payload["reasonCodes"][0].startswith("unknown_config_operation")
        )


if __name__ == "__main__":
    unittest.main()
