"""三通道日志用例：JSONL 字段、stderr 进度、级别阈值、脱敏与安装阶段打点。

外部文件与 stderr 全部通过临时基地和 StringIO 替身隔离，不触碰真实主目录。
"""

from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401  路径注入（scripts）

import installation
import logging_setup

SRC_DIR = Path(__file__).resolve().parents[1]
TOOLS = ("opencode",)


def build_package(root: Path) -> Path:
    """构造日志打点用的最小发布包。

    Args:
        root: 临时根目录。

    Returns:
        发布包根目录。
    """
    package = root / "package"
    for name in ("agents", "adapters", "templates"):
        shutil.copytree(SRC_DIR / name, package / name)
    scripts = package / "scripts"
    scripts.mkdir(parents=True, exist_ok=True)
    (scripts / "harness.py").write_text("# 占位入口\n", encoding="utf-8")
    (package / "VERSION").write_text("0.1.0\n", encoding="utf-8")
    return package


class LoggingTests(unittest.TestCase):
    """JSONL 九字段、文件名一致、stderr 进度与脱敏。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.base = Path(self.temp.name) / "home" / installation.BASE_DIR_NAME

    def make_run(self, *, level: str = "info") -> logging_setup.RunContext:
        """创建固定 run-id 的运行上下文，便于断言文件名。"""
        return logging_setup.new_run(
            "install", base=self.base, level=level, run_id="unitrun01"
        )

    def test_jsonl_fields_and_stderr_progress(self) -> None:
        context = self.make_run()
        stderr = io.StringIO()
        secret_path = "https://example.test/p?token=supersecret&x=1"

        record = logging_setup.event(
            context,
            "validate_package",
            path=secret_path,
            status="ok",
            duration_ms=12,
            stream=stderr,
        )

        self.assertEqual(set(record), set(logging_setup.LOG_FIELDS))
        self.assertEqual(context.log_path.name, "install-unitrun01.jsonl")
        events = logging_setup.read_events(context)
        self.assertEqual(len(events), 1)
        self.assertEqual(events[0]["run"], "unitrun01")
        self.assertEqual(events[0]["op"], "install")
        self.assertEqual(events[0]["phase"], "validate_package")
        self.assertEqual(events[0]["durationMs"], 12)
        self.assertNotIn("supersecret", events[0]["path"])
        self.assertIn("token=***", events[0]["path"])
        progress = stderr.getvalue()
        self.assertIn("[unitrun01] validate_package ok", progress)
        self.assertIn("(12ms)", progress)
        self.assertEqual(len(progress.splitlines()), 1)

    def test_level_threshold_filters_lower_events(self) -> None:
        context = self.make_run(level="warn")
        stderr = io.StringIO()
        skipped = logging_setup.event(
            context, "debug_phase", level="debug", stream=stderr
        )
        written = logging_setup.event(
            context, "warn_phase", level="warn", stream=stderr
        )
        self.assertEqual(skipped, {})
        self.assertEqual(written["phase"], "warn_phase")
        self.assertEqual(len(logging_setup.read_events(context)), 1)
        self.assertEqual(len(stderr.getvalue().splitlines()), 1)

    def test_new_run_rejects_unknown_level(self) -> None:
        with self.assertRaises(ValueError):
            logging_setup.new_run("install", base=self.base, level="verbose")

    def test_mask_secrets_covers_common_keys(self) -> None:
        masked = logging_setup.mask_secrets("api_key=abc password=xyz token=t0")
        self.assertNotIn("abc", masked)
        self.assertNotIn("xyz", masked)
        self.assertNotIn("t0", masked)
        self.assertIn("api_key=***", masked)

    def test_event_accepts_non_string_status(self) -> None:
        context = self.make_run()
        stderr = io.StringIO()
        record = logging_setup.event(
            context, "prune_plugin_cache", status=3, stream=stderr
        )
        self.assertEqual(record["status"], "3")
        self.assertIn("prune_plugin_cache 3", stderr.getvalue())

    def test_install_emits_phase_events(self) -> None:
        root = self.base.parent.parent
        package = build_package(root)
        home = self.base.parent
        phases: list[str] = []
        with mock.patch.dict(
            os.environ, {installation.HOME_ENV: str(home)}, clear=False
        ):
            installation.install(
                installation.InstallRequest(
                    package=package, tools=TOOLS, dry_run=True
                ),
                log=lambda phase, **_fields: phases.append(phase),
            )
        self.assertIn("validate_package", phases)
        self.assertIn("assemble", phases)
        self.assertIn("plan_only", phases)


if __name__ == "__main__":
    unittest.main()
