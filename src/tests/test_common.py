"""公共底层用例：SHA-256 摘要、文件写入与路径越界防护。"""

from __future__ import annotations

import hashlib
import json
import os
import tempfile
import unittest
from pathlib import Path
from unittest import mock

import _bootstrap  # noqa: F401  路径注入（scripts）

from common import (
    Blocked,
    DecisionRequired,
    REPARSE_POINT,
    is_link,
    remove_link,
    safe,
    save,
    sha,
)


class ShaTests(unittest.TestCase):
    """sha 的行为。"""

    def test_sha_matches_hashlib(self) -> None:
        self.assertEqual(sha(b"my-harness"), hashlib.sha256(b"my-harness").hexdigest())

    def test_sha_is_sensitive_to_content(self) -> None:
        self.assertNotEqual(sha(b"a"), sha(b"b"))


class SaveTests(unittest.TestCase):
    """save 的行为。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_save_creates_missing_parent_directories(self) -> None:
        target = self.root / "deep" / "nested" / "note.txt"
        save(target, "内容")
        self.assertEqual(target.read_text(encoding="utf-8"), "内容")

    def test_save_writes_bytes_verbatim(self) -> None:
        target = self.root / "raw.bin"
        save(target, b"\x00\x01")
        self.assertEqual(target.read_bytes(), b"\x00\x01")

    def test_save_writes_utf8_json_for_dict(self) -> None:
        target = self.root / "data.json"
        save(target, {"需求": "登录"})
        self.assertEqual(
            json.loads(target.read_text(encoding="utf-8")), {"需求": "登录"}
        )

    def test_save_keeps_lf_newlines_without_platform_translation(self) -> None:
        # 受管文件哈希用于判定人工改动，换行必须跨平台一致（不得转成 CRLF）。
        target = self.root / "note.md"
        save(target, "第一行\n第二行\n")
        self.assertEqual(target.read_bytes(), "第一行\n第二行\n".encode("utf-8"))


class SafeTests(unittest.TestCase):
    """safe 的行为。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)

    def tearDown(self) -> None:
        self.temp.cleanup()

    def test_safe_returns_path_inside_root(self) -> None:
        target = safe(self.root, Path("a") / "b.txt")
        self.assertEqual(target, self.root.resolve() / "a" / "b.txt")

    def test_safe_rejects_path_escape(self) -> None:
        with self.assertRaises(Blocked) as raised:
            safe(self.root, "../escape.txt")
        self.assertIn("unsafe_path", str(raised.exception))


class LinkHelperTests(unittest.TestCase):
    """is_link / remove_link 助手行为。"""

    def setUp(self) -> None:
        self.temp = tempfile.TemporaryDirectory()
        self.root = Path(self.temp.name)
        self.addCleanup(self.temp.cleanup)

    def test_is_link_false_for_plain_directory(self) -> None:
        folder = self.root / "plain"
        folder.mkdir()
        self.assertFalse(is_link(folder))

    def test_remove_link_is_noop_for_plain_path(self) -> None:
        folder = self.root / "plain"
        folder.mkdir()
        remove_link(folder)
        self.assertTrue(folder.is_dir(), "remove_link 对非链接必须是空操作")

    def test_is_link_true_for_posix_symlink(self) -> None:
        if os.name == "nt":
            self.skipTest("POSIX symlink 分支仅在非 Windows 执行")
        import os as _os

        target = self.root / "target"
        target.mkdir()
        link = self.root / "link"
        link.symlink_to(target, target_is_directory=True)
        self.assertTrue(is_link(link))
        _os.utime(target, None)  # 确保目标存在，避免被平台清理

    def test_reparse_point_constant(self) -> None:
        self.assertEqual(REPARSE_POINT, 0x400)

    def test_create_link_windows_does_not_decode_mklink_output(self) -> None:
        """Windows mklink 输出为本地编码，subprocess 不得设 text=True（否则读取线程 UTF-8 解码崩溃）。"""
        import common

        link = self.root / "link"
        target = self.root / "target"
        target.mkdir()
        with mock.patch.object(common.os, "name", "nt"), mock.patch.object(
            common.subprocess, "run"
        ) as run:
            common.create_link(link, target)
        run.assert_called_once()
        kwargs = run.call_args.kwargs
        self.assertNotIn("text", kwargs, "text=True 会触发本地编码输出的 UTF-8 解码异常")
        self.assertNotIn("encoding", kwargs, "不应指定强制编码解码 mklink 输出")
        self.assertTrue(kwargs.get("capture_output"), "仍应捕获输出以避免污染控制台")


class ExceptionContractTests(unittest.TestCase):
    """异常类型契约：上层按类型映射退出码。"""

    def test_blocked_is_value_error_for_legacy_catchers(self) -> None:
        self.assertTrue(issubclass(Blocked, ValueError))

    def test_decision_required_is_not_blocked(self) -> None:
        self.assertFalse(issubclass(DecisionRequired, Blocked))


if __name__ == "__main__":
    unittest.main()
