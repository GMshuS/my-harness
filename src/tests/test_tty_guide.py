"""TTY 引导用例：工具/agent 双参数补全、门禁与失败回退。

验收用例：TtyGuideTests::test_missing_tools_prompts_both_flags。
所有交互均用内存流替身，不连接真实终端、不修改用户主目录。
"""

from __future__ import annotations

import argparse
import io
import tempfile
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401  路径注入（scripts）

import render
import tty_guide
from common import DecisionRequired

SRC_DIR = Path(__file__).resolve().parents[1]


class TtyStream(io.StringIO):
    """带 isatty 开关的内存文本流，用于隔离 TTY 判定。"""

    def __init__(self, initial_value: str = "", *, tty: bool = False) -> None:
        """构造文本流。

        Args:
            initial_value: 初始文本。
            tty: ``isatty`` 返回值。
        """
        super().__init__(initial_value)
        self.is_tty = tty

    def isatty(self) -> bool:
        """返回模拟的终端判定。"""
        return self.is_tty


class TtyGuideTests(unittest.TestCase):
    """TTY 引导核心路径与回退路径。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.args = argparse.Namespace(
            operation="install",
            tools=None,
            agent=None,
            package=str(SRC_DIR),
            workspace=self.temp.name,
        )

    def make_tools_error(self) -> DecisionRequired:
        """构造 install 缺工具时的决策异常。

        Returns:
            带引导元数据的 DecisionRequired。
        """
        return DecisionRequired(
            "select_tool_required: opencode, codex",
            data={
                "kind": "tools",
                "choices": ["opencode", "codex"],
                "prompt": "请选择目标工具",
                "multi": True,
            },
        )

    def test_missing_tools_prompts_both_flags(self) -> None:
        output = TtyStream(tty=True)
        patched = tty_guide.guide(
            self.make_tools_error(),
            self.args,
            stdin=TtyStream("codex\ndev-flow-code\n"),
            stdout=output,
        )

        self.assertIsNotNone(patched, "有效输入应返回可重放参数")
        assert patched is not None
        self.assertEqual(patched.tools, "codex")
        self.assertEqual(patched.agent, "dev-flow-code")
        prompt = output.getvalue()
        self.assertIn("目标工具", prompt)
        self.assertIn("agent", prompt)
        lines = [line.strip() for line in prompt.splitlines()]
        for candidate in ("1. opencode", "2. codex", "5. dev-flow-code"):
            self.assertEqual(lines.count(candidate), 1, "候选项只应列出一次")

    def test_blank_input_selects_all_tools_and_all_agents(self) -> None:
        patched = tty_guide.guide(
            self.make_tools_error(),
            self.args,
            stdin=TtyStream("\n\n"),
            stdout=TtyStream(),
        )

        self.assertIsNotNone(patched)
        assert patched is not None
        self.assertEqual(patched.tools, "opencode,codex")
        self.assertIsNone(patched.agent, "全部 agent 应保持缺省语义")

    def test_can_guide_requires_tty_and_human_mode(self) -> None:
        self.assertFalse(
            tty_guide.can_guide(
                mode=render.MODE_AUTO,
                env={},
                stdin=TtyStream(),
                stdout=TtyStream(tty=True),
            )
        )
        self.assertFalse(
            tty_guide.can_guide(
                mode=render.MODE_JSON,
                env={},
                stdin=TtyStream(tty=True),
                stdout=TtyStream(tty=True),
            )
        )
        self.assertTrue(
            tty_guide.can_guide(
                mode=render.MODE_AUTO,
                env={},
                stdin=TtyStream(tty=True),
                stdout=TtyStream(tty=True),
            )
        )

    def test_force_json_env_blocks_guide(self) -> None:
        self.assertFalse(
            tty_guide.can_guide(
                mode=render.MODE_AUTO,
                env={render.NO_COLOR_ENV: "1"},
                stdin=TtyStream(tty=True),
                stdout=TtyStream(tty=True),
            )
        )

    def test_eof_falls_back_to_none(self) -> None:
        patched = tty_guide.guide(
            self.make_tools_error(),
            self.args,
            stdin=TtyStream(""),
            stdout=TtyStream(),
        )
        self.assertIsNone(patched)

    def test_invalid_tool_selection_falls_back_to_none(self) -> None:
        patched = tty_guide.guide(
            self.make_tools_error(),
            self.args,
            stdin=TtyStream("bogus\ndev-flow-code\n"),
            stdout=TtyStream(),
        )
        self.assertIsNone(patched)

    def test_unknown_decision_kind_falls_back_to_none(self) -> None:
        error = DecisionRequired("manual_review_required")
        patched = tty_guide.guide(
            error,
            argparse.Namespace(operation="doctor"),
            stdin=TtyStream("anything\n"),
            stdout=TtyStream(),
        )
        self.assertIsNone(patched)


class TemplateGuideTests(unittest.TestCase):
    """模板引导：只补 args.template，不写 *-flow-state.json。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.workspace = Path(self.temp.name)
        self.args = argparse.Namespace(
            operation="init",
            workspace=str(self.workspace),
            template=None,
        )

    def make_template_error(self) -> DecisionRequired:
        """构造 init 缺模板时的决策异常。

        Returns:
            带候选清单的 DecisionRequired。
        """
        return DecisionRequired(
            "template_selection_required: prd,dev",
            data={
                "kind": "template",
                "missing": ["prd", "dev"],
                "candidates": {
                    "prd": [
                        {"name": "prd-standard", "version": "1.0", "path": "/t/p.md"}
                    ],
                    "dev": [
                        {
                            "name": "dev-standard",
                            "version": "1.0",
                            "path": "/t/d.md",
                        }
                    ],
                },
                "project": str(self.workspace / ".zmcpz-harness"),
            },
        )

    def test_template_guide_does_not_write_flow_state(self) -> None:
        output = TtyStream()

        patched = tty_guide.guide(
            self.make_template_error(),
            self.args,
            stdin=TtyStream("1\n1\n"),
            stdout=output,
        )

        self.assertIsNotNone(patched)
        assert patched is not None
        self.assertEqual(
            patched.template, ["prd:prd-standard@1.0", "dev:dev-standard@1.0"]
        )
        self.assertIn("请选择", output.getvalue())
        self.assertEqual(
            sorted(
                path.relative_to(self.workspace).as_posix()
                for path in self.workspace.rglob("*")
            ),
            [],
            "引导层只补参数，不得落盘任何文件（含 *-flow-state.json）",
        )

    def test_template_guide_appends_to_existing_selection(self) -> None:
        self.args.template = ["test:null"]

        patched = tty_guide.guide(
            self.make_template_error(),
            self.args,
            stdin=TtyStream("\n\n"),
            stdout=TtyStream(),
        )

        self.assertIsNotNone(patched)
        assert patched is not None
        self.assertEqual(
            patched.template,
            ["test:null", "prd:prd-standard@1.0", "dev:dev-standard@1.0"],
            "已有选择必须保留，空输入取首个候选",
        )


if __name__ == "__main__":
    unittest.main()
