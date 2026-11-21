"""导入安全用例：系统 Python 无第三方依赖时仍可解析入口并加载协议层。

子进程内先拦截 ``yaml`` / ``jsonschema`` 的导入，再运行入口或导入模块：
即使把入口 ``scripts`` 注入 ``sys.path``，也能证明被测试的
路径没有触碰任何第三方依赖。
"""

from __future__ import annotations

import subprocess
import sys
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401  路径注入（用例本身不直接导入内部模块）

SRC_DIR = Path(__file__).resolve().parents[1]
HARNESS_PY = SRC_DIR / "scripts" / "harness.py"
SCRIPTS_DIR = SRC_DIR / "scripts"

# 守护 runner：mode=run 执行目标脚本，mode=import 仅导入 F-1 涉及的模块。
GUARDED_RUNNER = """
import builtins
import runpy
import sys

_real_import = builtins.__import__
_blocked = {"yaml", "jsonschema"}


def _guarded_import(name, *args, **kwargs):
    if name.split(".")[0] in _blocked:
        raise ImportError("third-party import blocked: " + name)
    return _real_import(name, *args, **kwargs)


builtins.__import__ = _guarded_import
_mode = sys.argv[1]
if _mode == "run":
    _target = sys.argv[2]
    sys.argv = [_target, *sys.argv[3:]]
    runpy.run_path(_target, run_name="__main__")
else:
    sys.path.insert(0, sys.argv[2])
    import harness
    import adapters
    import init
    import configuration
    print("imported")
"""


class ImportSafetyTests(unittest.TestCase):
    """零第三方依赖下的可执行性与模块可加载性。"""

    def run_guarded(
        self, mode: str, *arguments: str
    ) -> subprocess.CompletedProcess[str]:
        """在拦截第三方导入的子进程中执行守护 runner。

        Args:
            mode: ``run`` 执行目标脚本，``import`` 仅导入协议模块。
            arguments: runner 的后续参数。

        Returns:
            带 UTF-8 解码输出的完成结果。
        """
        return subprocess.run(
            [sys.executable, "-X", "utf8", "-c", GUARDED_RUNNER, mode, *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            check=False,
        )

    def test_help_runs_without_third_party_import(self) -> None:
        completed = self.run_guarded("run", str(HARNESS_PY), "--help")
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("可用子命令", completed.stdout)
        self.assertNotIn("third-party import blocked", completed.stderr)

    def test_no_subcommand_runs_without_third_party_import(self) -> None:
        completed = self.run_guarded("run", str(HARNESS_PY))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("可用子命令", completed.stdout)

    def test_protocol_modules_import_without_third_party(self) -> None:
        completed = self.run_guarded("import", str(SCRIPTS_DIR))
        self.assertEqual(completed.returncode, 0, completed.stderr)
        self.assertIn("imported", completed.stdout)


if __name__ == "__main__":
    unittest.main()
