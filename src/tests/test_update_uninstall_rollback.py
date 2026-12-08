"""update / uninstall / rollback 用例：冲突保护、回退、dry-run 与命令接线。

复用 install 的发布包构造方式（真实 agents/adapters/templates + 最小 scripts + VERSION），
基地与发现目录经 ZMCPZ_HARNESS_HOME 注入临时目录，绝不写真实主目录。
承接 E-1 的待补充：归属清单哈希、备份/快照结构、人工改动保留语义在此统一验证。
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
import installation
import render
from common import Blocked, sha

SRC_DIR = Path(__file__).resolve().parents[1]
HARNESS_PY = SRC_DIR / "scripts" / "harness.py"
PACKAGE_COPY_DIRS = ("agents", "adapters", "templates")
TOOLS = ("opencode", "codex")
VERSION_TEXT = "0.1.0"
NEXT_VERSION_TEXT = "0.2.0"


def build_package(root: Path, version: str = VERSION_TEXT, marker: str = "") -> Path:
    """构造结构完整的发布包，可指定版本与正文标记（模拟版本升级差异）。

    Args:
        root: 临时根目录。
        version: 写入 VERSION 的文本。
        marker: 追加到 dev-code.md 正文末尾的标记，用于制造新旧版本差异。

    Returns:
        发布包根目录。
    """
    package = root / "package"
    for name in PACKAGE_COPY_DIRS:
        shutil.copytree(SRC_DIR / name, package / name, dirs_exist_ok=True)
    scripts = package / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "harness.py").write_text("# 占位入口\n", encoding="utf-8")
    (package / "VERSION").write_text(version + "\n", encoding="utf-8")
    if marker:
        body = package / "agents" / "dev-flow-code.md"
        text = body.read_text(encoding="utf-8")
        body.write_text(text + "\n" + marker + "\n", encoding="utf-8")
    return package


def discovery_path(tool: str, agent: str, root: Path) -> Path:
    """按 manifest 声明解析成品路径。

    Args:
        tool: 工具名。
        agent: agent 名。
        root: 工具发现目录的用户根。

    Returns:
        成品文件绝对路径。
    """
    manifest = adapters.load_manifest(tool)
    extension = manifest["extension"]
    return adapters.discovery_dir(manifest, "user", root) / (agent + extension)


class WriteCommandBase(unittest.TestCase):
    """写命令用例基类：临时用户级根 + 初始安装。"""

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
        installation.install(
            installation.InstallRequest(package=self.package, tools=TOOLS)
        )

    @property
    def base(self) -> Path:
        """基地目录路径。"""
        return self.home / installation.BASE_DIR_NAME

    def manifest(self) -> dict[str, Any]:
        """读取归属清单。"""
        return json.loads(
            (self.base / installation.MANIFEST_NAME).read_text(encoding="utf-8")
        )

    def _version(self) -> str:
        """读取归属清单记录的版本（基地不再保存 VERSION 文件）。"""
        return str(self.manifest().get("version"))

    def latest_backup(self) -> Path:
        """返回最近一次备份目录。"""
        backups = sorted((self.base / installation.BACKUPS_DIR_NAME).iterdir())
        return backups[-1]

    def create_runtime_dirs(self) -> tuple[Path, Path]:
        """在基地内造出 .venv 与 logs 目录。

        Returns:
            ``(.venv 目录, 日志文件路径)``。
        """
        venv = self.base / installation.VENV_DIR_NAME
        (venv / "Lib" / "site-packages").mkdir(parents=True, exist_ok=True)
        (venv / "pyvenv.cfg").write_text("home = fixture\n", encoding="utf-8")
        logs = self.base / installation.LOGS_DIR_NAME
        logs.mkdir(exist_ok=True)
        log_file = logs / "install-run.jsonl"
        log_file.write_text("{}\n", encoding="utf-8")
        return venv, log_file


class UpdateTests(WriteCommandBase):
    """update：从发布包刷新基地并重刷工具，含冲突保护与版本语义。"""

    def test_update_refreshes_base_and_records_mode(self) -> None:
        newer = build_package(
            self.root / "v2", version=NEXT_VERSION_TEXT, marker="新增段落"
        )
        request = installation.InstallRequest(package=newer, tools=TOOLS)
        result = installation.update(request)

        self.assertEqual(result["mode"], "update")
        self.assertEqual(result["previousVersion"], VERSION_TEXT)
        self.assertEqual(result["version"], NEXT_VERSION_TEXT)
        self.assertEqual(
            self._version(),
            NEXT_VERSION_TEXT,
        )
        self.assertEqual(self.manifest()["version"], NEXT_VERSION_TEXT)
        self.assertTrue(result["backup"], "真实 update 必须产生备份")

    def test_modified_agent_preserved_without_force(self) -> None:
        target = discovery_path("opencode", "dev-flow-code", self.home)
        original = target.read_text(encoding="utf-8")
        target.write_text(original + "\n人工补充\n", encoding="utf-8")
        newer = build_package(self.root / "v2b", version=NEXT_VERSION_TEXT)

        with self.assertRaises(Blocked) as blocked:
            installation.update(installation.InstallRequest(package=newer, tools=TOOLS))
        self.assertTrue(str(blocked.exception).startswith("managed_conflict"))
        self.assertIn("人工补充", target.read_text(encoding="utf-8"), "未加 force 必须保留人工改动")
        self.assertEqual(
            self._version(),
            VERSION_TEXT,
            "冲突阻断时不得推进版本",
        )

    def test_update_with_force_overwrites_modified_agent(self) -> None:
        target = discovery_path("opencode", "dev-flow-code", self.home)
        original = target.read_text(encoding="utf-8")
        target.write_text(original + "\n人工补充\n", encoding="utf-8")
        newer = build_package(self.root / "v2c", version=NEXT_VERSION_TEXT)

        result = installation.update(
            installation.InstallRequest(package=newer, tools=TOOLS, force=True)
        )

        self.assertNotIn("人工补充", target.read_text(encoding="utf-8"))
        self.assertEqual(result["version"], NEXT_VERSION_TEXT)

    def test_update_requires_existing_installation(self) -> None:
        fresh = self.root / "fresh-home"
        fresh.mkdir()
        with mock.patch.dict(os.environ, {installation.HOME_ENV: str(fresh)}):
            with self.assertRaises(Blocked) as blocked:
                installation.update(
                    installation.InstallRequest(package=self.package, tools=TOOLS)
                )
        self.assertIn("missing_installation_manifest", str(blocked.exception))

    def test_update_accepts_manifest_without_files_section(self) -> None:
        manifest = self.manifest()
        self.assertNotIn("files", manifest, "新清单只登记 assembly")
        newer = build_package(self.root / "v2f", version=NEXT_VERSION_TEXT)

        result = installation.update(
            installation.InstallRequest(package=newer, tools=TOOLS)
        )

        self.assertEqual(result["mode"], "update")
        self.assertEqual(result["previousVersion"], VERSION_TEXT)
        self.assertEqual(result["version"], NEXT_VERSION_TEXT)
        self.assertEqual(self.manifest()["version"], NEXT_VERSION_TEXT)
        self.assertFalse(
            (self.base / installation.VERSION_NAME).exists(),
            "update 不得再向基地落盘 VERSION",
        )

    def test_update_rejects_running_from_base_itself(self) -> None:
        # 把发布包指成基地本身，update 应识别「自己更新自己」并阻断。
        with self.assertRaises(Blocked) as blocked:
            installation.update(
                installation.InstallRequest(package=self.base, tools=TOOLS)
            )
        self.assertIn(
            "update_requires_independent_release_package", str(blocked.exception)
        )

    def test_update_dry_run_reports_plan_without_write(self) -> None:
        newer = build_package(
            self.root / "v2d", version=NEXT_VERSION_TEXT, marker="新增段落"
        )
        result = installation.update(
            installation.InstallRequest(package=newer, tools=TOOLS, dry_run=True)
        )

        self.assertTrue(result["dryRun"])
        self.assertEqual(result["mode"], "update")
        self.assertEqual(result["previousVersion"], VERSION_TEXT)
        self.assertEqual(
            self._version(),
            VERSION_TEXT,
            "dry-run 不得改变基地版本",
        )
        self.assertIsNone(result["backup"])

    def test_update_dry_run_with_conflict_still_passes(self) -> None:
        target = discovery_path("opencode", "dev-flow-code", self.home)
        text = target.read_text(encoding="utf-8")
        target.write_text(text + "\n人工补充\n", encoding="utf-8")
        newer = build_package(
            self.root / "v2e", version=NEXT_VERSION_TEXT, marker="新增段落"
        )

        result = installation.update(
            installation.InstallRequest(package=newer, tools=TOOLS, dry_run=True)
        )

        self.assertTrue(result["dryRun"])
        self.assertTrue(result["conflicts"], "dry-run 必通，且应完整暴露冲突面")


class UninstallTests(WriteCommandBase):
    """uninstall：只删归属清单内哈希一致的文件，保留人工改动。"""

    def test_uninstall_removes_owned_files_and_manifest(self) -> None:
        target = discovery_path("codex", "dev-flow-code", self.home)

        result = installation.uninstall(installation.UninstallRequest())

        self.assertTrue(result["full"])
        self.assertFalse(target.exists())
        self.assertFalse((self.base / installation.MANIFEST_NAME).exists())
        self.assertIn("codex/dev-flow-code", result["removed"]["agents"])
        self.assertEqual(
            result["removed"]["files"],
            [],
            "归属清单只登记成品，基地代码副本不在卸载范围内",
        )
        self.assertEqual(
            [
                item["status"]
                for item in result["agents"]
                if item["tool"] == "codex"
            ][:1],
            ["remove"],
        )

    def test_full_uninstall_keeps_venv_and_logs(self) -> None:
        venv, log_file = self.create_runtime_dirs()

        result = installation.uninstall(installation.UninstallRequest())

        self.assertTrue(result["full"])
        self.assertFalse(result["venv"]["removed"], "全量卸载不再删除 .venv")
        self.assertTrue(venv.exists(), "全量卸载必须保留基地 .venv 以便重装复用")
        self.assertEqual(
            Path(result["venv"]["path"]),
            venv,
        )
        self.assertTrue(log_file.exists(), "logs/ 必须保留以便卸载后追溯")
        self.assertTrue(result["logsKept"])
        self.assertIn(".venv", result["hint"])
        human = render.human_summary("uninstall", "passed", [], result)
        self.assertIn(".venv", human)

    def test_partial_uninstall_keeps_venv(self) -> None:
        venv, log_file = self.create_runtime_dirs()

        result = installation.uninstall(
            installation.UninstallRequest(tools=("codex",), scope="partial")
        )

        self.assertFalse(result["full"])
        self.assertFalse(result["venv"]["removed"])
        self.assertTrue(venv.exists())
        self.assertTrue(log_file.exists())

    def test_uninstall_rejects_invalid_scope(self) -> None:
        with self.assertRaises(Blocked) as blocked:
            installation.uninstall(installation.UninstallRequest(scope="side"))
        self.assertTrue(str(blocked.exception).startswith("invalid_uninstall_scope"))

    def test_partial_uninstall_requires_tools(self) -> None:
        with self.assertRaises(Blocked) as blocked:
            installation.uninstall(installation.UninstallRequest(scope="partial"))
        self.assertTrue(
            str(blocked.exception).startswith("partial_uninstall_requires_tools")
        )

    def test_uninstall_preserves_modified_agent(self) -> None:
        target = discovery_path("codex", "dev-flow-code", self.home)
        text = target.read_text(encoding="utf-8")
        target.write_text(text + "\n人工补充\n", encoding="utf-8")

        result = installation.uninstall(installation.UninstallRequest())

        statuses = {
            item["agent"]: item["status"]
            for item in result["agents"]
            if item["tool"] == "codex"
        }
        self.assertEqual(statuses["dev-flow-code"], "preserve")
        self.assertIn("人工补充", target.read_text(encoding="utf-8"))

    def test_uninstall_selected_tool_only(self) -> None:
        opencode = discovery_path("opencode", "dev-flow-code", self.home)
        codex = discovery_path("codex", "dev-flow-code", self.home)

        result = installation.uninstall(installation.UninstallRequest(tools=("codex",)))

        self.assertFalse(result["full"])
        self.assertFalse(codex.exists())
        self.assertTrue(opencode.exists(), "未选中的工具成品必须保留")
        self.assertEqual(self.manifest()["tools"], ["opencode"])

    def test_uninstall_dry_run_deletes_nothing(self) -> None:
        target = discovery_path("codex", "dev-flow-code", self.home)

        result = installation.uninstall(installation.UninstallRequest(dry_run=True))

        self.assertTrue(result["dryRun"])
        self.assertTrue(target.exists())
        self.assertTrue((self.base / installation.MANIFEST_NAME).exists())

    def test_uninstall_dry_run_reports_preserved_runtime(self) -> None:
        venv, _log_file = self.create_runtime_dirs()

        result = installation.uninstall(installation.UninstallRequest(dry_run=True))

        self.assertFalse(result["venv"]["removed"], "预览阶段须可见 .venv 保留语义")
        self.assertEqual(Path(result["venv"]["path"]), venv)
        self.assertTrue(result["logsKept"], "预览阶段须可见 logs/ 保留语义")
        self.assertIn(".venv", result["hint"], "全量卸载的提示文案须在预览中给出")
        self.assertNotIn("removed", result, "dry-run 不产生真实删除结果")

    def test_uninstall_unknown_tool_blocked(self) -> None:
        with self.assertRaises(Blocked) as blocked:
            installation.uninstall(
                installation.UninstallRequest(tools=("no-such-tool",))
            )
        self.assertTrue(str(blocked.exception).startswith("tool_not_installed"))

    def test_uninstall_outside_home_agent_path_blocked(self) -> None:
        manifest = self.manifest()
        assembly = manifest["assembly"]
        assembly["codex"]["dev-flow-code"]["path"] = str(self.root / "outside.md")
        (self.base / installation.MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )
        with self.assertRaises(Blocked) as blocked:
            installation.uninstall(installation.UninstallRequest(tools=("codex",)))
        self.assertTrue(
            str(blocked.exception).startswith("assembly_path_outside_tool_home")
        )

    def test_uninstall_relative_agent_path_uses_dedicated_reason(self) -> None:
        manifest = self.manifest()
        assembly = manifest["assembly"]
        assembly["codex"]["dev-flow-code"]["path"] = "codex/dev-flow-code.toml"
        (self.base / installation.MANIFEST_NAME).write_text(
            json.dumps(manifest, ensure_ascii=False), encoding="utf-8"
        )

        with self.assertRaises(Blocked) as blocked:
            installation.uninstall(installation.UninstallRequest(tools=("codex",)))

        self.assertTrue(
            str(blocked.exception).startswith("assembly_path_not_absolute"),
            "相对路径无法确定落点，reason code 必须区别于「路径越界」",
        )


class RollbackTests(WriteCommandBase):
    """rollback：从基地内备份恢复，严格限定备份位置与快照完整性。

    E-1 语义：非中断场景会以 post.json 校验当前状态无并发改动后才恢复，
    因此「回退刚完成的写操作」是主场景；事后人为改动会被 post 校验拦下。
    """

    def test_rollback_restores_pre_update_state(self) -> None:
        newer = build_package(
            self.root / "v2r", version=NEXT_VERSION_TEXT, marker="升级段落"
        )
        installation.update(installation.InstallRequest(package=newer, tools=TOOLS))
        self.assertEqual(
            self._version(),
            NEXT_VERSION_TEXT,
        )
        update_backup = self.latest_backup()

        result = installation.rollback(
            installation.RollbackRequest(backup=update_backup)
        )

        self.assertFalse(result["dryRun"])
        self.assertTrue(result["restore"])
        self.assertEqual(
            self._version(),
            VERSION_TEXT,
            "rollback 应把基地恢复到 update 之前的版本",
        )

    def test_rollback_restores_only_manifest_and_products(self) -> None:
        newer = build_package(self.root / "v2g", version=NEXT_VERSION_TEXT)
        installation.update(installation.InstallRequest(package=newer, tools=TOOLS))
        backup = self.latest_backup()

        result = installation.rollback(installation.RollbackRequest(backup=backup))

        self.assertIn("base:" + installation.MANIFEST_NAME, result["restore"])
        self.assertEqual(self.manifest()["version"], VERSION_TEXT)
        self.assertFalse(
            (self.base / installation.VERSION_NAME).exists(),
            "rollback 只恢复归属清单与成品，不恢复基地 VERSION",
        )

    def test_rollback_rejects_backup_outside_installation(self) -> None:
        outside = self.root / "fake-backup"
        outside.mkdir()
        with self.assertRaises(Blocked) as blocked:
            installation.rollback(installation.RollbackRequest(backup=outside))
        self.assertTrue(
            str(blocked.exception).startswith("backup_outside_installation")
        )

    def test_rollback_blocks_on_post_write_concurrent_change(self) -> None:
        target = discovery_path("codex", "dev-flow-code", self.home)
        text = target.read_text(encoding="utf-8")
        target.write_text(text + "\n人工补充\n", encoding="utf-8")
        backup = self.latest_backup()
        with self.assertRaises(Blocked) as blocked:
            installation.rollback(installation.RollbackRequest(backup=backup))
        self.assertTrue(str(blocked.exception).startswith("rollback_concurrent_change"))

    def test_rollback_dry_run_restores_nothing(self) -> None:
        backup = self.latest_backup()
        version_before = self._version()

        result = installation.rollback(
            installation.RollbackRequest(backup=backup, dry_run=True)
        )

        self.assertTrue(result["dryRun"])
        # 首次 install 的备份快照条目原本都不存在，回退时应删除本次新建的文件。
        self.assertTrue(result["remove"])
        self.assertEqual(
            self._version(),
            version_before,
            "dry-run 不得改变任何文件",
        )

    def test_rollback_blocks_on_corrupt_backup(self) -> None:
        backup = self.latest_backup()
        snapshot = backup / "snapshot.json"
        document = json.loads(snapshot.read_text(encoding="utf-8"))
        # 把一个原本不存在的条目伪造成有内容且哈希不符，_verify_backup_files 应检出损坏。
        document["entries"][0]["sha"] = sha(b"tampered")
        snapshot.write_text(json.dumps(document, ensure_ascii=False), encoding="utf-8")

        with self.assertRaises(Blocked) as blocked:
            installation.rollback(installation.RollbackRequest(backup=backup))
        self.assertTrue(str(blocked.exception).startswith("corrupt_backup"))


class WriteCommandCliTests(WriteCommandBase):
    """命令层接线：update / uninstall / rollback 经 harness 分派后输出 JSON 与退出码。"""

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
            [sys.executable, "-X", "utf8", str(HARNESS_PY), *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
            env=env,
        )

    def test_update_command_returns_json_and_exit_0(self) -> None:
        completed = self.run_cli(
            "update", "--dry-run", "--tools", "opencode", "--package", str(self.package)
        )
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["operation"], "update")
        self.assertEqual(payload["status"], "passed")
        self.assertEqual(payload["data"]["mode"], "update")

    def test_uninstall_command_dry_run_exit_0(self) -> None:
        completed = self.run_cli("uninstall", "--dry-run", "--tools", "codex")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["operation"], "uninstall")
        self.assertFalse(payload["data"]["full"])

    def test_rollback_command_requires_backup_argument_exit_2(self) -> None:
        completed = self.run_cli("rollback")
        self.assertEqual(completed.returncode, 2, completed.stderr)
        payload = json.loads(completed.stdout)
        self.assertEqual(payload["reasonCodes"], ["backup_required"])


if __name__ == "__main__":
    unittest.main()
