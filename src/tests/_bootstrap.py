"""测试引导：把 scripts 前插入 sys.path，供用例以短名导入内部模块。

用法：每个测试模块首行写下 ``import _bootstrap  # noqa: F401`` 即完成路径注入。
scripts 为 flat-import 目录（无 ``__init__.py``）；第三方依赖由基地 .venv 提供。
"""

from __future__ import annotations

import sys
from pathlib import Path

TESTS_DIR = Path(__file__).resolve().parent
SRC_DIR = TESTS_DIR.parent
SCRIPTS_DIR = SRC_DIR / "scripts"


def bootstrap() -> None:
    """把 scripts 前插到 sys.path，供短名导入内部模块。"""
    for directory in (SCRIPTS_DIR,):
        resolved = str(directory.resolve())
        if resolved in sys.path:
            sys.path.remove(resolved)
        sys.path.insert(0, resolved)


bootstrap()
