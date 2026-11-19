"""离线依赖准备：探测发布包 scripts/_vendor 中的第三方依赖是否可被选定解释器导入。

只做探测与结构化报告，不做 pip 安装、不联网（相对 v1.13 去掉了 prepare/main：
本产品的依赖由发布包预置在 scripts/_vendor/，编码与运行阶段都不应触发安装动作）。
available(vendor)：在隔离子进程中导入 yaml 与 jsonschema，并校验 Draft 2020-12 可用。
report(vendor)：返回可判定的探测结果，供 doctor 与安装前校验复用。

本模块无命令行入口，被其他脚本以短名导入；只读，不写任何文件。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
VENDOR_DIR = SCRIPTS_DIR / "_vendor"
REQUIRED_MODULES = ("yaml", "jsonschema")
PROBE_TIMEOUT_SECONDS = 60

# 隔离模式（-I）加载：不读 PYTHONPATH 与用户 site-packages，只认显式前插的依赖目录。
_PROBE_CODE = (
    "import sys;"
    "sys.path.insert(0, sys.argv[1]);"
    "import yaml, jsonschema;"
    "jsonschema.Draft202012Validator.check_schema({'type': 'object'})"
)


def vendor_dir(vendor: Path | str | None = None) -> Path:
    """返回依赖目录。

    Args:
        vendor: 显式的依赖目录；为空时取与本源文件同级的 ``_vendor``。

    Returns:
        依赖目录路径（不做存在性校验）。
    """
    return Path(vendor) if vendor is not None else VENDOR_DIR


def available(vendor: Path | str | None = None) -> bool:
    """探测依赖目录能否被当前解释器导入。

    Args:
        vendor: 依赖目录；为空时取 ``scripts/_vendor``。

    Returns:
        导入并完成 schema 自检返回 True，否则 False（含目录缺失、超时、解释器不可用）。
    """
    try:
        result = subprocess.run(
            [sys.executable, "-I", "-B", "-c", _PROBE_CODE, str(vendor_dir(vendor))],
            capture_output=True,
            timeout=PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def report(vendor: Path | str | None = None) -> dict[str, object]:
    """返回可直接放进命令输出 data 的探测结果。

    Args:
        vendor: 依赖目录；为空时取 ``scripts/_vendor``。

    Returns:
        含 vendor 路径、解释器版本、必需模块清单与可用性结论的字典。
    """
    directory = vendor_dir(vendor)
    return {
        "vendor": str(directory),
        "python": sys.version.split()[0],
        "modules": list(REQUIRED_MODULES),
        "available": available(directory),
    }
