"""命令行统一入口：把用户命令分派给确定性辅助模块，不调用模型、不推进业务流程。

调用：``harness <子命令> [参数]``，或 ``python -X utf8 scripts/harness.py <子命令> [参数]``；
无子命令或 ``--help`` 时打印总帮助。子命令包括 component/install/update/uninstall/
rollback/init/templates/config/doctor，各自有独立 ``--help``。
输入：命令行参数与操作涉及的文件；第三方依赖由基地 .venv 提供。
输出：stdout 为 ``{"schemaVersion":1,"operation":...,"status":...,
"reasonCodes":[],"data":{}}`` JSON（``--help`` 除外），诊断信息写 stderr。
退出码：0 成功、1 执行错误、2 检查完成但阻断、3 需人工决定。
副作用：由子命令决定；``--dry-run`` 对写命令通用，只回计划清单不落盘。

本入口只做分派；``scripts/`` 为 flat-import 目录（无 ``__init__.py``），
其余 .py 是内部模块，用户不直接运行它们。
"""

from __future__ import annotations

import argparse
import copy
import os
import re
import sys
import unicodedata
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

SCRIPTS_DIR = Path(__file__).resolve().parent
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

# 业务依赖由 .venv 的 site-packages 提供；不再注入 _vendor（D12/D13）。
# scripts 仍需入栈，确保内部模块以短名导入优先于第三方同名模块。
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

# 顶层只保留无第三方依赖的模块（common 为纯标准库）。
# yaml / jsonschema 以及依赖它们的 adapters / init / installation / configuration
# 均下沉到真正使用的 handler 内，使系统 Python 无依赖也能解析 --help 并进入 bootstrap。
import logging_setup  # noqa: E402  纯标准库日志模块，启动期即可加载
import tty_guide  # noqa: E402  纯标准库交互引导模块，启动期即可加载
from common import Blocked, DecisionRequired  # noqa: E402
from render import MODE_AUTO, MODE_JSON, render_json, render_result  # noqa: E402


class ProtocolParser(argparse.ArgumentParser):
    """把 argparse 的参数错误转成协议阻断，保证 stdout 始终是 JSON。"""

    def __init__(self, *args: Any, **kwargs: Any) -> None:
        """构造解析器并关闭长选项前缀缩写，确保 ``--tool`` 不再冒充 ``--tools``。

        Args:
            *args: 透传给 ``ArgumentParser`` 的位置参数。
            **kwargs: 透传给 ``ArgumentParser`` 的关键字参数。
        """
        kwargs.setdefault("allow_abbrev", False)
        super().__init__(*args, **kwargs)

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


def _phase_logger(args: argparse.Namespace) -> Callable[..., None] | None:
    """从命名空间取出本次运行的日志上下文，构造阶段回调。

    Args:
        args: 已解析参数；``_run_context`` 由 ``main`` 在分派前注入。

    Returns:
        可直接传给业务模块的阶段回调；未注入运行上下文时为 None。
    """
    context = getattr(args, "_run_context", None)
    if context is None:
        return None

    def log_phase(phase: str, **fields: object) -> None:
        """把一个阶段事件写入本次运行日志。"""
        logging_setup.event(context, phase, **fields)

    return log_phase


def handle_install(args: argparse.Namespace) -> dict[str, object]:
    """执行 install：组装成品到工具发现目录 + 写归属清单（基地只存状态）。

    Args:
        args: 已解析的命令行参数（``--package`` / ``--tools`` / ``--agent`` /
            ``--force`` / ``--dry-run``）。

    Returns:
        ``installation.install`` 的安装摘要。

    Raises:
        Blocked: 传入了多余位置参数，或安装前置校验失败。
        DecisionRequired: 未显式指定 ``--tools`` 且基地无安装记录。
    """
    import installation  # 延迟导入：业务逻辑依赖 .venv 内的第三方包

    if args.argument:
        raise Blocked("invalid_arguments: install 不接受位置参数")
    request = installation.InstallRequest(
        package=_package_root(args),
        tools=installation.parse_tools(args.tools),
        agents=installation.parse_agents(getattr(args, "agent", None)),
        force=args.force,
        dry_run=args.dry_run,
    )
    return installation.install(request, log=_phase_logger(args))


def handle_update(args: argparse.Namespace) -> dict[str, object]:
    """执行 update：从发布包重刷已装工具并更新归属清单。

    Args:
        args: 已解析的命令行参数。

    Returns:
        ``installation.update`` 的更新摘要（含 ``mode=update``）。

    Raises:
        Blocked: 多余位置参数、基地未安装、从基地自身运行或归属冲突未加 force。
    """
    import installation  # 延迟导入：业务逻辑依赖 .venv 内的第三方包

    if args.argument:
        raise Blocked("invalid_arguments: update 不接受位置参数")
    request = installation.InstallRequest(
        package=_package_root(args),
        tools=installation.parse_tools(args.tools),
        agents=installation.parse_agents(getattr(args, "agent", None)),
        force=args.force,
        dry_run=args.dry_run,
    )
    return installation.update(request, log=_phase_logger(args))


def handle_uninstall(args: argparse.Namespace) -> dict[str, object]:
    """执行 uninstall：按归属清单删除成品，保留人工改动与运行环境。

    Args:
        args: 已解析的命令行参数。

    Returns:
        ``installation.uninstall`` 的卸载摘要（含 ``venv.removed=false``）。

    Raises:
        Blocked: 多余位置参数、清单缺失或工具未安装。
    """
    import installation  # 延迟导入：业务逻辑依赖 .venv 内的第三方包

    if args.argument:
        raise Blocked("invalid_arguments: uninstall 不接受位置参数")
    request = installation.UninstallRequest(
        tools=installation.parse_tools(args.tools),
        dry_run=args.dry_run,
        scope=getattr(args, "scope", "full"),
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
    import installation  # 延迟导入：业务逻辑依赖 .venv 内的第三方包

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
    import init  # 延迟导入：业务逻辑依赖 .venv 内的第三方包

    if args.argument:
        raise Blocked("invalid_arguments: init 不接受位置参数")
    request = init.InitRequest(
        workspace=_require_workspace(args),
        package=_package_root(args),
        template_dev=args.template_dev,
        template_prd=args.template_prd,
        force=args.force,
        dry_run=args.dry_run,
        template=getattr(args, "template", None),
    )
    return init.init(request)


def handle_config(args: argparse.Namespace) -> dict[str, object]:
    """执行 config 子操作：``resolve`` 只读解析，``link`` 写入个人本机路径。

    Args:
        args: 已解析的命令行参数；位置参数为 ``resolve`` / ``link``（缺省 resolve）。

    Returns:
        ``resolve`` 返回四键结果；``link`` 返回写入摘要。

    Raises:
        Blocked: 子操作未知、缺 workspace 或配置非法。
    """
    operation = args.argument or "resolve"
    if operation not in CONFIG_OPERATIONS:
        raise Blocked("unknown_config_operation: " + str(operation))
    workspace = _require_workspace(args)
    import configuration  # 延迟导入：jsonschema 由基地 .venv 提供

    if operation == "link":
        return configuration.link(
            workspace,
            force=bool(getattr(args, "force", False)),
            dry_run=bool(getattr(args, "dry_run", False)),
            interactive=_config_interactive(args),
        )
    return configuration.resolve(workspace)


def _config_interactive(args: argparse.Namespace) -> bool:
    """判断 ``config link`` 是否可进入询问（复用 tty_guide 的 TTY 判定）。

    Args:
        args: 已解析的命令行参数（``--json`` 会强制关闭询问）。

    Returns:
        输出为 human 且 stdin 为终端时返回 True。
    """
    mode = MODE_JSON if getattr(args, "json", False) else MODE_AUTO
    return tty_guide.can_guide(
        mode=mode, env=os.environ, stdin=sys.stdin, stdout=sys.stdout
    )


def handle_templates(args: argparse.Namespace) -> dict[str, object]:
    """执行 templates：查询模板有效值、命中路径与候选（test 类别预留为空）。

    Args:
        args: 已解析的命令行参数（``--kind`` / ``--workspace`` / ``--package``）。

    Returns:
        模板查询结果：``kind`` / ``effective`` / ``source`` / ``effectivePath`` /
        ``candidates`` / ``unique`` / ``warnings``，test 类别附 ``reserved=True``。

    Raises:
        Blocked: 模板类别非法或项目级模板声明损坏。
    """
    import templates_cmd  # 延迟导入：模板候选解析可能用到第三方包

    return templates_cmd.query(
        kind=args.kind,
        workspace=_require_workspace(args),
        package=_package_root(args),
    )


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
    import configuration  # 延迟导入：jsonschema 由基地 .venv 提供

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
    "templates": handle_templates,
    "config": handle_config,
    "doctor": handle_doctor,
}

# 设计文档已定义但本产品明确不实现的两个命令（见 plan §7 全局排除项）。
UNAVAILABLE_OPERATIONS: frozenset[str] = frozenset({"precheck-product", "digest"})

# config 子操作：resolve 只读解析，link 写入个人本机路径。
CONFIG_OPERATIONS: tuple[str, ...] = ("resolve", "link")

# 每个子命令帮助按 openspec 的「调用形态 / 输入 / 输出 / 退出码」四段式组织。
# 元组依次为：一句话摘要、调用、输入、输出。
SUBCOMMAND_HELP: dict[str, tuple[str, str, str, str]] = {
    "component": (
        "把需求名合法化为目录组件名",
        "component <需求名>",
        "需求名，可含中文、空格与路径分隔符。",
        "data.component 为合法化后的目录名。",
    ),
    "install": (
        "安装发布包到基地并组装到目标工具",
        "install [--tools 名称[,名称...]] [--agent 名称|前缀*] [--package 路径] "
        "[--force] [--dry-run]",
        "发布包路径、目标工具与 agent 清单、覆盖策略。",
        "安装摘要：版本、工具、文件计数与成品清单、降级、冲突、备份。",
    ),
    "update": (
        "从发布包重刷已装工具并更新归属清单",
        "update [--tools 名称[,名称...]] [--agent 名称|前缀*] [--package 路径] "
        "[--force] [--dry-run]",
        "发布包路径、目标工具与 agent 清单。",
        "安装摘要并附 mode=update。",
    ),
    "uninstall": (
        "按归属清单删除成品并保留人工改动与运行环境",
        "uninstall [--scope full|partial] [--tools 名称[,名称...]] [--dry-run]",
        "卸载范围与目标工具清单；full 只删成品并保留 .venv 与 logs/。",
        "卸载摘要：删除与保留清单、venv 保留提示。",
    ),
    "rollback": (
        "从基地内备份快照恢复",
        "rollback <备份目录> [--dry-run]",
        "基地 backups/ 下的备份目录路径。",
        "回退摘要：恢复与删除清单。",
    ),
    "init": (
        "检测基地、建项目骨架、播种四配置并选定模板",
        "init [--template 类别:名称|名称] [--workspace 路径] [--dry-run]",
        "项目工作区、发布包路径与统一模板选择（支持前缀模糊匹配，可重复）。",
        "初始化摘要：骨架、配置清单、模板候选与最终选择。",
    ),
    "templates": (
        "查询模板有效值、命中路径与候选（test 类别已预留为空）",
        "templates --kind prd|dev|test",
        "模板类别。",
        "模板查询结果：effective、source、effectivePath、candidates、unique。",
    ),
    "config": (
        "解析项目配置（resolve）或写入个人本机路径（link）",
        "config [resolve|link] [--force] [--dry-run] [--workspace 路径]",
        "项目工作区与子操作；link 逐条询问知识库本机路径（空输入=跳过）。",
        "resolve 输出四键结果；link 输出 written / path / sources / dryRun。",
    ),
    "doctor": (
        "只读检查安装完整性与配置一致性",
        "doctor [--workspace 路径]",
        "项目工作区。",
        "检查报告，含 issues 清单；无问题时原样返回。",
    ),
}
EXIT_CODE_NOTE = "退出码：0 成功、1 执行错误、2 阻断、3 需人工决定。"


def _subcommand_description(name: str) -> str:
    """拼装单个子命令的四段式帮助文本。

    Args:
        name: 已在 ``SUBCOMMAND_HELP`` 登记的子命令名。

    Returns:
        含调用、输入、输出与退出码的说明文本。
    """
    _summary, invocation, inputs, output = SUBCOMMAND_HELP[name]
    return (
        "调用：" + invocation + "\n"
        "输入：" + inputs + "\n"
        "输出：" + output + "\n" + EXIT_CODE_NOTE
    )


def build_parser() -> argparse.ArgumentParser:
    """构建子命令化解析器与全局参数。

    全局参数同时登记在顶级与每个子命令上，因此既可写在子命令之前也可写在之后；
    子命令侧以 ``SUPPRESS`` 作为缺省，未显式给出时不会覆盖顶级已解析的全局值。

    Returns:
        顶级解析器；``operation`` 为 None 时由 ``main`` 打印总帮助。
    """
    common = argparse.ArgumentParser(add_help=False)
    common.add_argument("--workspace", type=Path, help="项目工作区路径（缺省为当前目录）")
    common.add_argument("--package", type=Path, help="发布包路径，缺省为入口所在目录")
    common.add_argument("--json", action="store_true", help="强制 JSON 输出（TTY 下生效）")
    common.add_argument("--verbose", action="store_true", help="展开文件明细")
    common.add_argument(
        "--log-level",
        choices=("debug", "info", "warn", "error"),
        default="info",
        help="stderr 与日志文件阈值，默认 info",
    )

    # 子命令侧副本：把全局参数缺省改为 SUPPRESS，未显式给出时不在解析子命令的
    # 命名空间写入默认值，从而保留顶级已解析的全局参数（M-001）。
    child_common = copy.deepcopy(common)
    for _action in child_common._actions:
        _action.default = argparse.SUPPRESS

    result = ProtocolParser(
        prog="zmcpz-harness",
        description="zmcpz-harness 命令入口：跨工具开发工作流框架的确定性辅助命令",
        epilog=(
            "不可用命令：precheck-product、digest（设计保留，当前不实现）。\n"
            + EXIT_CODE_NOTE
        ),
        parents=[common],
    )
    subparsers = result.add_subparsers(
        dest="operation",
        required=False,
        metavar="子命令",
        title="可用子命令",
        description="省略子命令时打印本帮助并以 0 退出",
    )

    component_parser = subparsers.add_parser(
        "component",
        help=SUBCOMMAND_HELP["component"][0],
        description=_subcommand_description("component"),
        parents=[child_common],
    )
    component_parser.add_argument(
        "argument", nargs="?", help="需求名（缺省由 handler 报 component_argument_required）"
    )

    for name in ("install", "update"):
        parser = subparsers.add_parser(
            name,
            help=SUBCOMMAND_HELP[name][0],
            description=_subcommand_description(name),
            parents=[child_common],
        )
        parser.add_argument("argument", nargs="?", help="保留位：当前不接受位置参数")
        parser.add_argument("--tools", help="目标工具，逗号分隔，如 opencode,codex")
        parser.add_argument(
            "--agent",
            help="目标 agent 精确名或前缀通配（如 dev-code、dev*）；缺省为全部",
        )
        parser.add_argument(
            "--force", action="store_true", help="覆盖被人工修改过的受管理文件"
        )
        parser.add_argument("--dry-run", action="store_true", help="只输出计划，不落盘")

    uninstall_parser = subparsers.add_parser(
        "uninstall",
        help=SUBCOMMAND_HELP["uninstall"][0],
        description=_subcommand_description("uninstall"),
        parents=[child_common],
    )
    uninstall_parser.add_argument("argument", nargs="?", help="保留位：当前不接受位置参数")
    uninstall_parser.add_argument("--tools", help="目标工具，逗号分隔")
    uninstall_parser.add_argument(
        "--scope",
        choices=("full", "partial"),
        default="full",
        help="卸载范围；full 只删成品并保留 .venv 与 logs/（默认 full）",
    )
    uninstall_parser.add_argument("--dry-run", action="store_true", help="只输出计划，不落盘")

    rollback_parser = subparsers.add_parser(
        "rollback",
        help=SUBCOMMAND_HELP["rollback"][0],
        description=_subcommand_description("rollback"),
        parents=[child_common],
    )
    rollback_parser.add_argument(
        "argument", nargs="?", help="备份目录路径（缺省由 handler 报 backup_required）"
    )
    rollback_parser.add_argument("--dry-run", action="store_true", help="只输出计划，不落盘")

    init_parser = subparsers.add_parser(
        "init",
        help=SUBCOMMAND_HELP["init"][0],
        description=_subcommand_description("init"),
        parents=[child_common],
    )
    init_parser.add_argument("argument", nargs="?", help="保留位：当前不接受位置参数")
    init_parser.add_argument(
        "--template",
        action="append",
        metavar="类别:名称|名称",
        help="统一模板选择，可重复；支持名称/版本前缀模糊匹配",
    )
    init_parser.add_argument("--template-dev", help="兼容字段：开发模板名或 名称@版本")
    init_parser.add_argument("--template-prd", help="兼容字段：PRD 模板名或 名称@版本")
    init_parser.add_argument(
        "--force", action="store_true", help="覆盖被人工修改过的配置文件"
    )
    init_parser.add_argument("--dry-run", action="store_true", help="只输出计划，不落盘")

    templates_parser = subparsers.add_parser(
        "templates",
        help=SUBCOMMAND_HELP["templates"][0],
        description=_subcommand_description("templates"),
        parents=[child_common],
    )
    templates_parser.add_argument(
        "--kind", choices=("prd", "dev", "test"), required=True, help="模板类别"
    )

    config_parser = subparsers.add_parser(
        "config",
        help=SUBCOMMAND_HELP["config"][0],
        description=_subcommand_description("config"),
        parents=[child_common],
    )
    config_parser.add_argument(
        "argument", nargs="?", help="子操作：resolve（缺省）或 link"
    )
    config_parser.add_argument(
        "--force", action="store_true", help="link：按 config.yaml 声明的 localPath 补齐，不询问"
    )
    config_parser.add_argument(
        "--dry-run", action="store_true", help="link：只输出计划，不落盘"
    )

    doctor_parser = subparsers.add_parser(
        "doctor",
        help=SUBCOMMAND_HELP["doctor"][0],
        description=_subcommand_description("doctor"),
        parents=[child_common],
    )
    doctor_parser.add_argument("argument", nargs="?", help="保留位：当前不接受位置参数")

    # 不可用命令仍登记为子命令，便于总帮助标注并在分派时给出稳定的 reasonCode。
    for name in sorted(UNAVAILABLE_OPERATIONS):
        subparsers.add_parser(
            name,
            help="（不可用）设计保留，当前不实现",
            description="调用：" + name + "\n" + EXIT_CODE_NOTE,
            parents=[child_common],
        )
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


def render(
    operation: str, status: str, reason_codes: list[str], data: dict[str, object]
) -> str:
    """按 v1 协议渲染单行 JSON（保留既有调用方的兼容入口）。

    Args:
        operation: 操作名（解析失败时为 ``unknown``）。
        status: ``passed`` / ``blocked`` / ``incomplete``。
        reason_codes: 阻断或异常原因码清单。
        data: 操作结果数据。

    Returns:
        单行 JSON 文本（中文不转义）。
    """
    return render_json(operation, status, reason_codes, data)


def main(argv: Sequence[str] | None = None) -> int:
    """解析参数、分派执行并按 TTY / ``--json`` 分流输出结果。

    Args:
        argv: 命令行参数序列；为空时取 ``sys.argv``。

    Returns:
        进程退出码：0 成功、1 执行错误、2 阻断、3 需人工决定。
    """
    operation = "unknown"
    status = STATUS_INCOMPLETE
    reason_codes: list[str] = []
    data: dict[str, object] = {}
    exit_code = EXIT_ERROR
    mode = MODE_AUTO
    verbose = False
    run_context: logging_setup.RunContext | None = None
    guided = False
    try:
        parser = build_parser()
        args = parser.parse_args(argv)
        mode = MODE_JSON if getattr(args, "json", False) else MODE_AUTO
        verbose = bool(getattr(args, "verbose", False))
        if args.operation is None:
            parser.print_help()
            return EXIT_OK
        operation = args.operation
        run_context = logging_setup.new_run(
            operation, level=getattr(args, "log_level", logging_setup.DEFAULT_LEVEL)
        )
        args._run_context = run_context  # type: ignore[attr-defined]
        logging_setup.event(run_context, "start", status="begin")
        while True:
            try:
                status = STATUS_PASSED
                data = dispatch(args)
                exit_code = EXIT_OK
                break
            except DecisionRequired as error:
                retry: argparse.Namespace | None = None
                if not guided and tty_guide.can_guide(
                    mode=mode,
                    env=os.environ,
                    stdin=sys.stdin,
                    stdout=sys.stdout,
                ):
                    retry = tty_guide.guide(
                        error, args, stdin=sys.stdin, stdout=sys.stdout
                    )
                if retry is None:
                    status = STATUS_BLOCKED
                    reason_codes = [str(error)]
                    data = error.data
                    exit_code = EXIT_DECISION
                    break
                guided = True
                args = retry
                args._run_context = run_context  # type: ignore[attr-defined]
                logging_setup.event(run_context, "guide", status="retry")
                continue
    except (Blocked, ValueError) as error:
        status = STATUS_BLOCKED
        reason_codes = [str(error)]
        data = error.data if isinstance(error, Blocked) else {}
        exit_code = EXIT_BLOCKED
    except ImportError as error:
        print(str(error), file=sys.stderr)
        status = STATUS_INCOMPLETE
        reason_codes = [
            "runtime_dependencies_unavailable: "
            + str(error)
            + "; 请确认发布包运行环境完整"
        ]
        data = {}
        exit_code = EXIT_ERROR
    except OSError as error:
        print(str(error), file=sys.stderr)
        status = STATUS_INCOMPLETE
        reason_codes = [str(error)]
        data = {}
        exit_code = EXIT_ERROR
    if run_context is not None:
        logging_setup.event(
            run_context, "finish", status=status, level=logging_setup.DEFAULT_LEVEL
        )
    output = render_result(
        operation, status, reason_codes, data, mode=mode, verbose=verbose
    )
    print(output)
    return exit_code


if __name__ == "__main__":
    sys.exit(main())
