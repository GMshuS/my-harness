"""离线依赖准备用例：内嵌 _vendor 的可用性探测与结构化报告。

内嵌 jsonschema 依赖链含编译扩展（rpds 为 cp312 产物），可用性随解释器 ABI 变化，
因此用例断言「探测结论与直接导入结果一致」，而不是写死某个版本下的固定结论。
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

import _bootstrap  # noqa: F401  路径注入（scripts + _vendor）

import dependencies

IMPORT_PROBE = "import sys; sys.path.insert(0, sys.argv[1]); {statement}"


def directly_importable(vendor: Path, statement: str) -> bool:
    """在隔离子进程中直接执行导入语句，作为探测结果的对照基准。

    Args:
        vendor: 依赖目录。
        statement: 待执行的导入语句，如 ``import yaml``。

    Returns:
        语句执行成功返回 True。
    """
    completed = subprocess.run(
        [
            sys.executable,
            "-I",
            "-B",
            "-c",
            IMPORT_PROBE.format(statement=statement),
            str(vendor),
        ],
        capture_output=True,
        check=False,
    )
    return completed.returncode == 0


class VendorAvailabilityTests(unittest.TestCase):
    """available：只探测，不安装。"""

    def test_vendored_yaml_is_importable(self) -> None:
        self.assertTrue(
            directly_importable(dependencies.VENDOR_DIR, "import yaml"),
            "内嵌 yaml 为纯 Python 包，任何 3.11+ 解释器都应可导入",
        )

    def test_available_agrees_with_direct_import(self) -> None:
        expected = directly_importable(
            dependencies.VENDOR_DIR,
            "import yaml, jsonschema; jsonschema.Draft202012Validator"
            ".check_schema({'type': 'object'})",
        )
        self.assertEqual(
            dependencies.available(),
            expected,
            "available() 必须如实反映当前解释器能否导入内嵌依赖",
        )

    def test_missing_vendor_directory_is_unavailable(self) -> None:
        with tempfile.TemporaryDirectory() as temp:
            self.assertFalse(dependencies.available(Path(temp) / "absent"))

    def test_default_vendor_points_to_scripts_vendor(self) -> None:
        self.assertEqual(dependencies.vendor_dir(), dependencies.VENDOR_DIR)
        self.assertEqual(dependencies.VENDOR_DIR.name, "_vendor")
        self.assertEqual(dependencies.VENDOR_DIR.parent.name, "scripts")


class ReportTests(unittest.TestCase):
    """report：供 doctor 复用的探测摘要。"""

    def test_report_lists_modules_and_verdict(self) -> None:
        payload = dependencies.report()
        self.assertEqual(payload["modules"], list(dependencies.REQUIRED_MODULES))
        self.assertEqual(payload["available"], dependencies.available())
        self.assertEqual(payload["python"], sys.version.split()[0])
        self.assertTrue(str(payload["vendor"]).endswith("_vendor"))


if __name__ == "__main__":
    unittest.main()
