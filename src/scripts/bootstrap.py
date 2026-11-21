"""运行环境引导：定位 .venv、按需创建，并用其解释器执行业务命令。

系统 Python 只执行本模块的引导逻辑（纯标准库、零第三方依赖）：
- 当前解释器已在 .venv 内 → re-exec 防循环，直接放行业务；
- .venv 已就绪 → re-exec 到 .venv 解释器执行业务；
- .venv 缺失：
  - ``--help`` / 无子命令 → 用系统 Python 打印帮助（帮助无需第三方依赖）；
  - ``install`` → 建 .venv + ``pip install -r requirements.txt`` + re-exec；
  - 其他子命令 → blocked（``venv_required``）。

结果枚举：``ready`` / ``bootstrapped`` / ``blocked``；失败 reasonCode 为
``venv_required`` 或 ``bootstrap_failed:<reason>``；blocked 的 data 携带
``venv`` / ``python`` / ``hint`` 供上层渲染引导提示。

本模块既可被 harness.py / 入口脚本调用，也可独立执行（``python bootstrap.py``）。
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path

BASE_DIR_NAME = ".zmcpz-harness"
VENV_DIR_NAME = ".venv"
HOME_ENV = "ZMCPZ_HARNESS_HOME"
REQUIREMENTS_NAME = "requirements.txt"
HARNESS_NAME = "harness.py"

RESULT_READY = "ready"
RESULT_BOOTSTRAPPED = "bootstrapped"
RESULT_BLOCKED = "blocked"

REASON_VENV_REQUIRED = "venv_required"
REASON_BOOTSTRAP_FAILED = "bootstrap_failed"

EXIT_OK = 0
EXIT_BLOCKED = 2

HINT_VENV_REQUIRED = "尚未安装运行环境，请先执行 install 完成引导。"
HINT_HELP = "帮助无需第三方依赖，使用系统 Python 直接执行。"
HINT_FAILED_PREFIX = "运行环境引导失败："

VALUE_FLAGS = frozenset({"--workspace", "--package", "--log-level"})
HELP_FLAGS = frozenset({"--help", "-h"})
INSTALL_COMMANDS = frozenset({"install", "update"})

SCRIPTS_DIR = Path(__file__).resolve().parent
SRC_ROOT = SCRIPTS_DIR.parent
REQUIREMENTS_FILE = SRC_ROOT / REQUIREMENTS_NAME


def venv_dir(base: Path) -> Path:
    """返回基地下的 .venv 目录路径（未创建）。

    Args:
        base: 用户级基地目录。

    Returns:
        ``<base>/.venv`` 路径。
    """
    return Path(base) / VENV_DIR_NAME


def venv_python(base: Path) -> Path:
    """返回 .venv 内的解释器路径（跨平台）。

    Args:
        base: 用户级基地目录。

    Returns:
        Windows 为 ``<base>/.venv/Scripts/python.exe``，其他平台为
        ``<base>/.venv/bin/python``。
    """
    directory = venv_dir(base)
    if os.name == "nt":
        return directory / "Scripts" / "python.exe"
    return directory / "bin" / "python"


def base_dir() -> Path:
    """返回用户级基地目录（口径与 installation.base_dir 一致）。

    Returns:
        ``<ZMCPZ_HARNESS_HOME 或 home>/.zmcpz-harness`` 的绝对路径。
    """
    override = os.environ.get(HOME_ENV)
    root = Path(override) if override else Path.home()
    return (root / BASE_DIR_NAME).resolve()


def running_in_venv() -> bool:
    """判断当前解释器是否已运行在 venv 内（re-exec 防循环）。

    Returns:
        ``sys.prefix`` 与 ``sys.base_prefix`` 不同则为 True。
    """
    return sys.prefix != sys.base_prefix


def command_of(argv: Sequence[str]) -> str:
    """从参数中提取子命令名，跳过带值全局参数及其值。

    Args:
        argv: 命令行参数（不含程序名）。

    Returns:
        子命令名；无子命令（仅全局参数或空）时返回空串。
    """
    index = 0
    while index < len(argv):
        token = argv[index]
        if token in VALUE_FLAGS:
            index += 2
            continue
        if token.startswith("-"):
            index += 1
            continue
        return token
    return ""


def is_help_request(argv: Sequence[str]) -> bool:
    """判断是否仅需打印帮助（无需 bootstrap）。

    Args:
        argv: 命令行参数（不含程序名）。

    Returns:
        参数为空或含 ``--help`` / ``-h`` 时为 True。
    """
    return not argv or any(token in HELP_FLAGS for token in argv)


@dataclass(frozen=True)
class BootstrapResult:
    """bootstrap 决策与执行的结构化结果。

    Attributes:
        result: ``ready`` / ``bootstrapped`` / ``blocked``。
        reason: blocked 的原因码；成功时为 None。
        data: 协议 data；blocked 时含 venv / python / hint。
        exit_code: 建议的进程退出码。
    """

    result: str
    reason: str | None
    data: dict[str, str]
    exit_code: int


@dataclass(frozen=True)
class BootstrapHooks:
    """可注入的引导执行点，便于测试隔离外部进程与文件系统。

    Attributes:
        venv_exists: 探测目标解释器是否就绪。
        create_venv: 在指定目录创建 venv，返回解释器路径。
        install_requirements: 用目标解释器安装依赖清单。
        reexec: 用指定解释器执行参数，返回退出码。
    """

    venv_exists: Callable[[Path], bool]
    create_venv: Callable[[Path], Path]
    install_requirements: Callable[[Path, Path], None]
    reexec: Callable[[Path, Sequence[str]], int]


def _probe_python(path: Path) -> bool:
    """探测解释器文件存在且可执行一条空语句。

    Args:
        path: 解释器路径。

    Returns:
        可用返回 True；不存在或执行失败返回 False。
    """
    if not path.is_file():
        return False
    try:
        completed = subprocess.run(
            [str(path), "-c", "import sys"],
            capture_output=True,
            check=False,
        )
    except OSError:
        return False
    return completed.returncode == 0


def _create_venv(venv_path: Path) -> Path:
    """用当前解释器在指定目录创建带 pip 的 venv。

    Args:
        venv_path: .venv 目录路径。

    Returns:
        新建 venv 的解释器路径。
    """
    import venv

    venv.EnvBuilder(with_pip=True).create(venv_path)
    return venv_python(venv_path.parent)


def _install_requirements(python: Path, requirements: Path) -> None:
    """用目标解释器安装固定版本的依赖清单。

    Args:
        python: venv 解释器路径。
        requirements: requirements.txt 路径。

    Raises:
        RuntimeError: pip 返回非零退出码。
    """
    completed = subprocess.run(
        [str(python), "-m", "pip", "install", "-r", str(requirements)],
        check=False,
    )
    if completed.returncode != 0:
        raise RuntimeError("pip_install_failed")


def _reexec(python: Path, argv: Sequence[str]) -> int:
    """用指定解释器执行 harness.py 并透传参数。

    Args:
        python: 目标解释器路径。
        argv: 传给 harness.py 的参数。

    Returns:
        子进程的退出码。
    """
    harness = SCRIPTS_DIR / HARNESS_NAME
    return subprocess.run(
        [str(python), "-X", "utf8", str(harness), *argv],
        check=False,
    ).returncode


def default_hooks() -> BootstrapHooks:
    """构造基于真实子进程与文件系统的引导执行点。

    Returns:
        使用默认实现的 ``BootstrapHooks``。
    """
    return BootstrapHooks(_probe_python, _create_venv, _install_requirements, _reexec)


def _failure_reason(error: OSError | RuntimeError) -> str:
    """把创建/安装异常映射为细分的失败原因。

    Args:
        error: create_venv 或 install_requirements 抛出的异常。

    Returns:
        ``permission_denied`` / ``pip_install_failed`` / ``create_failed``。
    """
    if isinstance(error, PermissionError):
        return "permission_denied"
    if isinstance(error, RuntimeError):
        return str(error) or "install_failed"
    return "create_failed"


def run_bootstrap(
    argv: Sequence[str],
    base: Path,
    hooks: BootstrapHooks,
    *,
    in_venv: bool = False,
    align_existing: bool = False,
) -> BootstrapResult:
    """按 .venv 状态与命令执行引导决策。

    Args:
        argv: 命令行参数（不含程序名）。
        base: 用户级基地目录。
        hooks: 可注入的执行点。
        in_venv: 当前解释器是否已在 venv 内，用于 re-exec 防循环。
        align_existing: venv 已就绪时，install / update 是否先重装依赖清单对齐版本。

    Returns:
        结构化 ``BootstrapResult``。
    """
    target = venv_python(base)
    data = {"venv": str(venv_dir(base)), "python": str(target), "hint": ""}
    if in_venv:
        return BootstrapResult(RESULT_READY, None, data, EXIT_OK)
    if hooks.venv_exists(target):
        if align_existing and command_of(argv) in INSTALL_COMMANDS:
            try:
                hooks.install_requirements(target, REQUIREMENTS_FILE)
            except (OSError, RuntimeError) as error:
                reason = REASON_BOOTSTRAP_FAILED + ":" + _failure_reason(error)
                failed = {**data, "hint": HINT_FAILED_PREFIX + str(error)}
                return BootstrapResult(RESULT_BLOCKED, reason, failed, EXIT_BLOCKED)
        code = hooks.reexec(target, argv)
        return BootstrapResult(RESULT_READY, None, {**data, "hint": ""}, code)
    if is_help_request(argv):
        code = hooks.reexec(Path(sys.executable), argv)
        return BootstrapResult(RESULT_READY, None, {**data, "hint": HINT_HELP}, code)
    if command_of(argv) != "install":
        blocked = {**data, "hint": HINT_VENV_REQUIRED}
        return BootstrapResult(
            RESULT_BLOCKED, REASON_VENV_REQUIRED, blocked, EXIT_BLOCKED
        )
    try:
        hooks.create_venv(venv_dir(base))
        hooks.install_requirements(target, REQUIREMENTS_FILE)
    except (OSError, RuntimeError) as error:
        reason = REASON_BOOTSTRAP_FAILED + ":" + _failure_reason(error)
        failed = {**data, "hint": HINT_FAILED_PREFIX + str(error)}
        return BootstrapResult(RESULT_BLOCKED, reason, failed, EXIT_BLOCKED)
    return BootstrapResult(
        RESULT_BOOTSTRAPPED,
        None,
        {**data, "hint": ""},
        hooks.reexec(target, argv),
    )


def main(argv: Sequence[str] | None = None) -> int:
    """引导入口：执行 bootstrap；blocked 时输出单行协议 JSON。

    成功分支的业务输出由 re-exec 的 harness.py 负责，本函数不再重复输出。

    Args:
        argv: 命令行参数；为空时取 ``sys.argv``。

    Returns:
        建议的进程退出码。
    """
    args = tuple(sys.argv[1:] if argv is None else argv)
    result = run_bootstrap(
        args,
        base_dir(),
        default_hooks(),
        in_venv=running_in_venv(),
        align_existing=True,
    )
    if result.result == RESULT_BLOCKED:
        payload = {
            "schemaVersion": 1,
            "operation": command_of(args) or "bootstrap",
            "status": "blocked",
            "reasonCodes": [result.reason],
            "data": result.data,
        }
        print(json.dumps(payload, ensure_ascii=False))
    return result.exit_code


if __name__ == "__main__":
    sys.exit(main())
