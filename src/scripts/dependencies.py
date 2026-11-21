"""运行环境依赖探测：检查基地 .venv 的解释器能否导入项目第三方依赖。

依赖由 ``requirements.txt`` 锁定、装在 ``<base>/.venv`` 内，系统 Python 只做
bootstrap。探测实现唯一收敛在 ``bootstrap.probe_interpreter``，本模块只做
venv 路径解析与结构化报告，不安装、不联网。

available(base)：复用 ``bootstrap.probe_interpreter`` 探测 .venv 解释器；
venv 缺失、解释器不可用或导入失败均返回 False。
report(base)：返回可放进命令输出 data 的探测结果，供 doctor 复用。
"""

from __future__ import annotations

import sys
from pathlib import Path

import bootstrap

REQUIRED_MODULES = ("yaml", "jsonschema")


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
        导入成功返回 True；venv 缺失、超时、解释器不可用返回 False。
    """
    return bootstrap.probe_interpreter(interpreter(base))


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
