"""渲染层用例：TTY 自动分流、--json 强制覆盖、verbose 明细与协议稳定性。

外部 TTY 判定通过伪流注入，进程调用通过 patch is_tty 隔离，不依赖真实终端。
"""

from __future__ import annotations

import io
import json
import unittest
from contextlib import redirect_stdout
from pathlib import Path
from typing import TextIO
from unittest.mock import patch

import _bootstrap  # noqa: F401  路径注入（scripts）
import harness
import render

SRC_DIR = Path(__file__).resolve().parents[1]
DATA = {
    "version": "0.1.0",
    "tools": ["opencode", "codex"],
    "agents": [{"tool": "opencode", "agent": "dev-flow-code"}],
    "files": {
        "write": ["agents/dev-flow-code.md", "VERSION"],
        "unchanged": ["scripts/harness.py"],
        "remove": [],
        "preserve": [],
    },
    "base": "C:/tmp/base",
}


class FakeStream:
    """提供可控 ``isatty`` 的文本流替身。"""

    def __init__(self, tty: bool) -> None:
        """保存终端判定结果。

        Args:
            tty: ``isatty`` 的返回值。
        """
        self.tty = tty

    def isatty(self) -> bool:
        """返回预设的终端判定。"""
        return self.tty


class RenderTests(unittest.TestCase):
    """分流规则：TTY 出摘要、非 TTY 与 --json 出协议 JSON。"""

    def test_tty_auto_summary_and_json_override(self) -> None:
        tty_stream: TextIO = FakeStream(True)  # type: ignore[assignment]
        summary = render.render_result(
            "install", "passed", [], DATA, stream=tty_stream, env={}
        )
        self.assertIn("✔ install 完成", summary)
        self.assertIn("工具：2", summary)
        self.assertNotIn("schemaVersion", summary)
        forced = render.render_result(
            "install",
            "passed",
            [],
            DATA,
            mode=render.MODE_JSON,
            stream=tty_stream,
            env={},
        )
        payload = json.loads(forced)
        self.assertEqual(payload["schemaVersion"], 1)
        self.assertEqual(payload["data"]["tools"], DATA["tools"])
        env_forced = render.render_result(
            "install", "passed", [], DATA, stream=tty_stream, env={"NO_COLOR": "1"}
        )
        self.assertEqual(json.loads(env_forced)["status"], "passed")

    def test_non_tty_always_single_line_json(self) -> None:
        output = render.render_result(
            "install",
            "passed",
            [],
            DATA,
            stream=FakeStream(False),  # type: ignore[arg-type]
        )
        self.assertEqual(len(output.splitlines()), 1)
        self.assertEqual(json.loads(output)["operation"], "install")

    def test_verbose_expands_file_details(self) -> None:
        stream: TextIO = FakeStream(True)  # type: ignore[assignment]
        plain = render.render_result(
            "install", "passed", [], DATA, stream=stream, env={}
        )
        verbose = render.render_result(
            "install", "passed", [], DATA, stream=stream, env={}, verbose=True
        )
        self.assertNotIn("写入 agents/dev-flow-code.md", plain)
        self.assertIn("写入 agents/dev-flow-code.md", verbose)
        self.assertIn("未变 scripts/harness.py", verbose)

    def test_blocked_summary_keeps_reason_codes_and_hint(self) -> None:
        stream: TextIO = FakeStream(True)  # type: ignore[assignment]
        output = render.render_result(
            "doctor",
            "blocked",
            ["doctor_blocked"],
            {"hint": "请先修复配置"},
            stream=stream,
            env={},
        )
        self.assertIn("doctor_blocked", output)
        self.assertIn("提示：请先修复配置", output)

    def test_resolve_mode_rejects_unknown(self) -> None:
        with self.assertRaises(ValueError):
            render.resolve_mode("quiet", tty=True, env={})


class HarnessRenderTests(unittest.TestCase):
    """harness.main 接线：TTY 自动摘要、--json 覆盖、非 TTY 保协议。"""

    def run_main(self, *arguments: str, tty: bool) -> str:
        """在伪 TTY 下调用 main 并捕获 stdout。

        Args:
            arguments: 命令行参数。
            tty: 伪终端判定值。

        Returns:
            stdout 捕获文本。
        """
        buffer = io.StringIO()
        with (
            patch.object(render, "is_tty", return_value=tty),
            redirect_stdout(buffer),
        ):
            harness.main(list(arguments))
        return buffer.getvalue()

    def test_tty_main_summary_and_json_flag(self) -> None:
        summary = self.run_main("templates", "--kind", "test", tty=True)
        self.assertIn("✔ templates 完成", summary)
        forced = self.run_main("templates", "--kind", "test", "--json", tty=True)
        payload = json.loads(forced)
        self.assertEqual(payload["data"]["kind"], "test")

    def test_non_tty_main_keeps_json_contract(self) -> None:
        output = self.run_main("templates", "--kind", "test", tty=False)
        payload = json.loads(output)
        self.assertEqual(payload["schemaVersion"], 1)
        self.assertEqual(payload["reasonCodes"], [])


if __name__ == "__main__":
    unittest.main()
