"""测试引导：把 scripts 与 scripts/_vendor 前插入 sys.path，供用例以短名导入内部模块。

用法：每个测试模块首行写下 ``import _bootstrap  # noqa: F401`` 即完成路径注入。
scripts 为 flat-import 目录（无 ``__init__.py``），因此 scripts 必须排在 _vendor 之前，
避免内部模块短名被内嵌第三方包遮蔽。
"""

from __future__ import annotations

import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SRC_DIR = TESTS_DIR.parent
SCRIPTS_DIR = SRC_DIR / "scripts"
VENDOR_DIR = SCRIPTS_DIR / "_vendor"


def bootstrap() -> None:
    """把 _vendor 与 scripts 依次前插到 sys.path（scripts 优先级更高）。"""
    for directory in (VENDOR_DIR, SCRIPTS_DIR):
        resolved = str(directory.resolve())
        if resolved in sys.path:
            sys.path.remove(resolved)
        sys.path.insert(0, resolved)


bootstrap()
