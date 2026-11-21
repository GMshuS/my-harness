"""运行环境依赖探测：检查基地 .venv 的解释器能否导入项目第三方依赖。

方案 B（plan 功能 F / D16-D18）：依赖由 ``requirements.txt`` 锁定、装在
``<base>/.venv`` 内，系统 Python 只做 bootstrap，不再依赖 ``scripts/_vendor``。
本模块只探测与结构化报告，不安装、不联网，纯标准库实现。

available(base)：用 .venv 解释器在隔离子进程内导入 yaml / jsonschema，
并校验 Draft 2020-12 可用；venv 缺失、解释器不可用或导入失败均返回 False。
report(base)：返回可放进命令输出 data 的探测结果，供 doctor 复用。
"""

from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import bootstrap

REQUIRED_MODULES = ("yaml", "jsonschema")
PROBE_TIMEOUT_SECONDS = 60

# 直接用目标解释器探测：其 site-packages 即 .venv 的依赖目录，无需注入路径。
# 不加 -I —— 该开关会屏蔽 venv 的 site-packages，导致探测恒失败。
_PROBE_CODE = (
    "import yaml, jsonschema;"
    "jsonschema.Draft202012Validator.check_schema({'type': 'object'})"
)


def base_root(base: Path | str | None = None) -> Path:
    """解析探测所用的用户级基地目录。

    Args:
        base: 显式基地目录；为空时按环境变量解析。

    Returns:
        基地目录绝对路径。
    """
    return Path(base).resolve() if base is not None else bootstrap.base_dir()


def venv_dir(base: Path | str | None = None) -> Path:
    """返回待探测的 .venv 目录路径。

    Args:
        base: 显式基地目录；为空时按环境变量解析。

    Returns:
        ``<base>/.venv`` 路径（不做存在性校验）。
    """
    return bootstrap.venv_dir(base_root(base))


def interpreter(base: Path | str | None = None) -> Path:
    """返回待探测的 .venv 解释器路径。

    Args:
        base: 显式基地目录；为空时按环境变量解析。

    Returns:
        跨平台解释器路径（Windows ``Scripts/python.exe``，POSIX ``bin/python``）。
    """
    return bootstrap.venv_python(base_root(base))


def available(base: Path | str | None = None) -> bool:
    """探测 .venv 能否导入项目依赖并完成 schema 自检。

    Args:
        base: 显式基地目录；为空时按环境变量解析。

    Returns:
        导入与自检成功返回 True；venv 缺失、超时、解释器不可用返回 False。
    """
    python = interpreter(base)
    if not python.is_file():
        return False
    try:
        result = subprocess.run(
            [str(python), "-B", "-c", _PROBE_CODE],
            capture_output=True,
            timeout=PROBE_TIMEOUT_SECONDS,
            check=False,
        )
    except (OSError, subprocess.SubprocessError):
        return False
    return result.returncode == 0


def report(base: Path | str | None = None) -> dict[str, object]:
    """返回供 doctor 复用的结构化探测结果。

    Args:
        base: 显式基地目录；为空时按环境变量解析。

    Returns:
        含 venv 路径、解释器路径、Python 版本、必需模块与可用性结论的字典。
    """
    return {
        "venv": str(venv_dir(base)),
        "python": str(interpreter(base)),
        "version": sys.version.split()[0],
        "modules": list(REQUIRED_MODULES),
        "available": available(base),
    }
