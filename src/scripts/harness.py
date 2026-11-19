"""命令行统一入口：把用户命令分派给确定性辅助模块，不调用模型、不推进业务流程。

调用：``harness <操作> [参数]``，或 ``python -X utf8 scripts/harness.py <操作> [参数]``。
输入：命令行参数与操作涉及的文件；第三方依赖只在 ``scripts/_vendor`` 内查找。
输出：stdout 为 ``{"schemaVersion":1,"operation":...,"status":...,"reasonCodes":[],"data":{}}``
JSON（``--help`` 除外），诊断信息写 stderr。
退出码：0 成功、1 执行错误、2 检查完成但阻断、3 需人工决定。
副作用：由子命令决定；``--dry-run`` 对写命令通用，只回计划清单不落盘。

本入口只做分派；``scripts/`` 为 flat-import 目录（无 ``__init__.py``），
其余 .py 是内部模块，用户不直接运行它们。
"""

from __future__ import annotations

import argparse
import json
import re
import sys
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path

SCRIPTS_DIR = Path(__file__).resolve().parent
VENDOR_DIR = SCRIPTS_DIR / "_vendor"
# 发布包根目录：`--package` 缺省时作为安装源。
SRC_ROOT = SCRIPTS_DIR.parent

SCHEMA_VERSION = 1
EXIT_OK = 0
EXIT_ERROR = 1
EXIT_BLOCKED = 2
EXIT_DECISION = 3

STATUS_PASSED = "passed"
STATUS_BLOCKED = "blocked"
STATUS_INCOMPLETE = "incomplete"

MAX_COMPONENT_LENGTH = 100
INVALID_COMPONENT_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')
RESERVED_WINDOWS_NAMES = re.compile(
    r"^(CON|PRN|AUX|NUL|COM[1-9]|LPT[1-9])(?:\.|$)", re.IGNORECASE
)

# 路径注入：_vendor 先入栈、scripts 后入栈，确保内部模块短名优先于第三方同名模块。
for _path in (VENDOR_DIR, SCRIPTS_DIR):
    _resolved = str(_path)
    if _resolved in sys.path:
        sys.path.remove(_resolved)
    sys.path.insert(0, _resolved)
del _path, _resolved

# 路径注入完成后才可导入内部模块（flat-import 短名，非包导入）。
import yaml  # noqa: E402
import adapters  # noqa: E402
import init  # noqa: E402
import installation  # noqa: E402
from common import Blocked, DecisionRequired  # noqa: E402


class ProtocolParser(argparse.ArgumentParser):
    """把 argparse 的参数错误转成协议阻断，保证 stdout 始终是 JSON。"""

    def error(self, message: str) -> None:
        """覆盖 argparse 的默认错误处理。

        Args:
            message: argparse 生成的错误说明。

        Raises:
            Blocked: 恒定抛出，交由 main 转成结构化结果。
        """
        raise Blocked("invalid_arguments: " + message)


def component(value: str) -> str:
    """把需求名合法化为可用的目录组件名。

    Args:
        value: 原始需求名（可含中文、空格、路径分隔符）。

    Returns:
        合法化后的目录组件名，非法字符替换为下划线，保留中文。

    Raises:
        Blocked: 合法化后为空，或结果仍为 ``.`` / ``..``。
    """
    normalized = unicodedata.normalize("NFC", value)
    normalized = INVALID_COMPONENT_CHARS.sub("_", normalized).rstrip(". ")
    if not normalized or normalized in (".", ".."):
        raise Blocked("invalid_component")
    if RESERVED_WINDOWS_NAMES.match(normalized):
        normalized = "_" + normalized
    normalized = normalized[:MAX_COMPONENT_LENGTH].rstrip(". ")
    if not normalized:
        raise Blocked("invalid_component")
    return normalized


def handle_component(args: argparse.Namespace) -> dict[str, object]:
    """执行 component 操作：只读地合法化需求名。

    Args:
        args: 已解析的命令行参数。

    Returns:
        ``{"component": <合法化后的目录名>}``。

    Raises:
        Blocked: 缺少需求名参数。
    """
    if not args.argument:
        raise Blocked("component_argument_required")
    return {"component": component(args.argument)}


Handler = Callable[[argparse.Namespace], dict[str, object]]


def _require_workspace(args: argparse.Namespace) -> Path:
    """取项目工作区参数（init / doctor / config 共用），未指定时取当前工作目录。

    Args:
        args: 已解析的命令行参数。

    Returns:
        解析后的工作区绝对路径；``--workspace`` 未提供时为当前工作目录。
    """
    if args.workspace is None:
        return Path.cwd().resolve()
    return Path(args.workspace).resolve()


def _package_root(args: argparse.Namespace) -> Path:
    """取发布包根目录（缺省为入口所在发布包根）。

    Args:
        args: 已解析的命令行参数。

    Returns:
        发布包根目录绝对路径。
    """
    return Path(args.package).resolve() if args.package else SRC_ROOT


def handle_install(args: argparse.Namespace) -> dict[str, object]:
    """执行 install：三层落盘 + 多工具组装 + 归属清单。

    Args:
        args: 已解析的命令行参数（``--package`` / ``--tool`` / ``--force`` / ``--dry-run``）。

    Returns:
        ``installation.install`` 的安装摘要。

    Raises:
        Blocked: 传入了多余位置参数，或安装前置校验失败。
        DecisionRequired: 未显式指定 ``--tool`` 且基地无安装记录。
    """
    if args.argument:
        raise Blocked("invalid_arguments: install 不接受位置参数")
    request = installation.InstallRequest(
        package=_package_root(args),
        tools=installation.parse_tools(args.tool),
        force=args.force,
        dry_run=args.dry_run,
    )
    return installation.install(request)


def handle_update(args: argparse.Namespace) -> dict[str, object]:
    """执行 update：从发布包刷新基地并重刷已装工具。

    Args:
        args: 已解析的命令行参数。

    Returns:
        ``installation.update`` 的更新摘要（含 ``mode=update``）。

    Raises:
        Blocked: 多余位置参数、基地未安装、从基地自身运行或归属冲突未加 force。
    """
    if args.argument:
        raise Blocked("invalid_arguments: update 不接受位置参数")
    request = installation.InstallRequest(
        package=_package_root(args),
        tools=installation.parse_tools(args.tool),
        force=args.force,
        dry_run=args.dry_run,
    )
    return installation.update(request)


def handle_uninstall(args: argparse.Namespace) -> dict[str, object]:
    """执行 uninstall：按归属清单删除受管文件，保留人工改动。

    Args:
        args: 已解析的命令行参数。

    Returns:
        ``installation.uninstall`` 的卸载摘要。

    Raises:
        Blocked: 多余位置参数、清单缺失或工具未安装。
    """
    if args.argument:
        raise Blocked("invalid_arguments: uninstall 不接受位置参数")
    request = installation.UninstallRequest(
        tools=installation.parse_tools(args.tool),
        dry_run=args.dry_run,
    )
    return installation.uninstall(request)


def handle_rollback(args: argparse.Namespace) -> dict[str, object]:
    """执行 rollback：从基地内备份快照恢复。

    Args:
        args: 已解析的命令行参数；位置参数为备份目录路径。

    Returns:
        ``installation.rollback`` 的回退摘要。

    Raises:
        Blocked: 未提供备份路径、备份越界或快照损坏。
    """
    if not args.argument:
        raise Blocked("backup_required")
    request = installation.RollbackRequest(
        backup=Path(args.argument),
        dry_run=args.dry_run,
    )
    return installation.rollback(request)


def handle_init(args: argparse.Namespace) -> dict[str, object]:
    """执行 init：项目骨架生成与模板选择。

    Args:
        args: 已解析的命令行参数。

    Returns:
        ``init.init`` 的初始化摘要。

    Raises:
        Blocked: 多余位置参数、基地未安装或配置样例缺失。
        DecisionRequired: 模板未显式选定（无 TTY 不猜）。
    """
    if args.argument:
        raise Blocked("invalid_arguments: init 不接受位置参数")
    request = init.InitRequest(
        workspace=_require_workspace(args),
        package=_package_root(args),
        template_dev=args.template_dev,
        template_prd=args.template_prd,
        force=args.force,
        dry_run=args.dry_run,
    )
    return init.init(request)


def handle_config(args: argparse.Namespace) -> dict[str, object]:
    """执行 config resolve：只读解析项目四配置为有效配置。

    Args:
        args: 已解析的命令行参数；位置参数须为 ``resolve``。

    Returns:
        ``configuration.resolve`` 的四键结果。

    Raises:
        Blocked: 子操作非 resolve、缺 workspace 或配置非法。
    """
    if args.argument not in (None, "resolve"):
        raise Blocked("unknown_config_operation: " + args.argument)
    workspace = _require_workspace(args)
    import configuration  # 延迟导入：jsonschema 受 _vendor/rpds 的 ABI 约束

    return configuration.resolve(workspace)


def handle_doctor(args: argparse.Namespace) -> dict[str, object]:
    """执行 doctor：只读检查安装完整性与配置一致性。

    Args:
        args: 已解析的命令行参数。

    Returns:
        ``configuration.doctor`` 的检查报告（含 ``issues``）；无问题时原样返回。

    Raises:
        Blocked: 多余位置参数、缺 workspace，或检查发现阻断项（携带 issues 数据）。
    """
    if args.argument:
        raise Blocked("invalid_arguments: doctor 不接受位置参数")
    workspace = _require_workspace(args)
    import configuration  # 延迟导入：jsonschema 受 _vendor/rpds 的 ABI 约束

    report = configuration.doctor(workspace)
    if report["issues"]:
        raise Blocked("doctor_blocked", data=report)
    return report


# 命令分派表：一个操作对应一个 handler；新增命令只需在此登记并实现 handler。
HANDLERS: dict[str, Handler] = {
    "component": handle_component,
    "install": handle_install,
    "update": handle_update,
    "uninstall": handle_uninstall,
    "rollback": handle_rollback,
    "init": handle_init,
    "config": handle_config,
    "doctor": handle_doctor,
}

# 设计文档已定义但本产品明确不实现的两个命令（见 plan §7 全局排除项）。
UNAVAILABLE_OPERATIONS: frozenset[str] = frozenset({"precheck-product", "digest"})


def build_parser() -> argparse.ArgumentParser:
    """构建命令行解析器。

    Returns:
        已声明全部通用参数的解析器；操作专属参数由各 handler 自行校验。
    """
    result = ProtocolParser(
        prog="harness",
        description="zmcpz-harness 命令入口：跨工具开发工作流框架的确定性辅助命令",
    )
    result.add_argument("operation", help="操作名，如 component")
    result.add_argument("argument", nargs="?", help="操作参数，如需求名")
    result.add_argument("--workspace", type=Path, help="项目工作区路径（缺省为当前目录）")
    result.add_argument("--package", type=Path, help="发布包路径，缺省为入口所在目录")
    result.add_argument("--tool", help="目标工具，逗号分隔，如 opencode,codex")
    result.add_argument("--template-dev", help="开发模板名")
    result.add_argument("--template-prd", help="PRD 模板名")
    result.add_argument("--force", action="store_true", help="覆盖被人工修改过的受管理文件")
    result.add_argument("--dry-run", action="store_true", help="只输出计划，不写任何文件")
    return result


def dispatch(args: argparse.Namespace) -> dict[str, object]:
    """按操作名分派到 handler。

    Args:
        args: 已解析的命令行参数。

    Returns:
        handler 返回的 data 字典。

    Raises:
        Blocked: 操作未知或尚未接入。
    """
    handler = HANDLERS.get(args.operation)
    if handler is not None:
        return handler(args)
    if args.operation in UNAVAILABLE_OPERATIONS:
        raise Blocked("operation_unavailable: " + args.operation)
    raise Blocked("unknown_operation: " + args.operation)


def render(operation: str, status: str, reason_codes: list[str], data: dict) -> str:
    """渲染统一输出结构。

    Args:
        operation: 操作名（解析失败时为 ``unknown``）。
        status: ``passed`` / ``blocked`` / ``incomplete``。
        reason_codes: 阻断或异常原因码清单。
        data: 操作结果数据。

    Returns:
        单行 JSON 文本（中文不转义）。
    """
    return json.dumps(
        {
            "schemaVersion": SCHEMA_VERSION,
            "operation": operation,
            "status": status,
            "reasonCodes": reason_codes,
            "data": data,
        },
        ensure_ascii=False,
    )


def main(argv: Sequence[str] | None = None) -> int:
    """解析参数、分派执行并输出结构化结果。

    Args:
        argv: 命令行参数序列；为空时取 ``sys.argv``。

    Returns:
        进程退出码：0 成功、1 执行错误、2 阻断、3 需人工决定。
    """
    operation = "unknown"
    try:
        args = build_parser().parse_args(argv)
        operation = args.operation
        output = render(operation, STATUS_PASSED, [], dispatch(args))
        exit_code = EXIT_OK
    except DecisionRequired as error:
        output = render(operation, STATUS_BLOCKED, [str(error)], error.data)
        exit_code = EXIT_DECISION
    except (Blocked, ValueError) as error:
        data = error.data if isinstance(error, Blocked) else {}
        output = render(operation, STATUS_BLOCKED, [str(error)], data)
        exit_code = EXIT_BLOCKED
    except ImportError as error:
        print(str(error), file=sys.stderr)
        output = render(operation, STATUS_INCOMPLETE, [
            "runtime_dependencies_unavailable: "
            + str(error)
            + "; 请确认发布包 scripts/_vendor 完整"
        ], {})
        exit_code = EXIT_ERROR
    except OSError as error:
        print(str(error), file=sys.stderr)
        output = render(operation, STATUS_INCOMPLETE, [str(error)], {})
        exit_code = EXIT_ERROR
    print(output)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
