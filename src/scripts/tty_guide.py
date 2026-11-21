"""TTY 引导：消费 DecisionRequired，交互补全 --tools / --agent / --template。

设计口径（plan 功能 D）：
- 仅有 TTY 且输出未被 ``--json`` / 强制 JSON 环境变量改写时才允许引导；
- 引导层只补参数、不替代业务判定，补参后由 ``harness.main`` 重放一次 handler；
- 一次决策只重放一次，EOF、非法输入或候选取不到时回退给协议层输出 blocked JSON。

本模块只用标准库与项目内纯标准库模块（render / flow_state / common），
第三方候选（agent 声明）在真正需要时才延迟导入 adapters。
"""

from __future__ import annotations

import argparse
import copy
import re
from collections.abc import Mapping, Sequence
from pathlib import Path
from typing import Any, TextIO

import flow_state
import render
from common import Blocked, DecisionRequired

SRC_ROOT = Path(__file__).resolve().parent.parent

KIND_TOOLS = "tools"
KIND_TEMPLATE = "template"
KINDS = (KIND_TOOLS, KIND_TEMPLATE)
TEMPLATE_KINDS = ("prd", "dev")

PROMPT_TOOLS = "请选择目标工具（序号或名称，逗号分隔；回车=全部）："
PROMPT_AGENT = "请选择 agent（序号或名称，逗号分隔；回车=全部）："
PROMPT_TEMPLATE = "请选择 {kind} 模板（序号或 名称@版本；回车=第一个候选）："

SELECTION_SEPARATOR = re.compile(r"[,，\s]+")
REASON_KINDS = (
    ("select_tool_required", KIND_TOOLS),
    ("template_selection_required", KIND_TEMPLATE),
)
FIRST_INDEX = 1


def can_guide(
    *, mode: str, env: Mapping[str, str], stdin: TextIO, stdout: TextIO
) -> bool:
    """判断当前环境是否允许进入交互引导。

    Args:
        mode: 渲染模式（``auto`` / ``json`` / ``human``）。
        env: 环境变量映射。
        stdin: 输入流，须具备 ``isatty`` 能力。
        stdout: 输出流，用于判断渲染分流是否已切到 human。

    Returns:
        同时满足「最终输出为 human」「stdin 为终端」时返回 True。
    """
    rendered = render.resolve_mode(mode, tty=render.is_tty(stdout), env=env)
    if rendered != render.MODE_HUMAN:
        return False
    detector = getattr(stdin, "isatty", None)
    if detector is None:
        return False
    try:
        return bool(detector())
    except (OSError, ValueError):
        return False


def guide(
    error: DecisionRequired,
    args: argparse.Namespace,
    *,
    stdin: TextIO,
    stdout: TextIO,
) -> argparse.Namespace | None:
    """按决策类型补参数，返回可重放的 args 副本。

    Args:
        error: 业务层抛出的决策请求。
        args: 已解析的命令行参数。
        stdin: 交互输入流。
        stdout: 交互提示输出流。

    Returns:
        已补全参数的新命名空间；无法引导时返回 None（调用方按 blocked JSON 处理）。
    """
    kind = _decision_kind(error, args)
    try:
        if kind == KIND_TOOLS:
            return _guide_tools(error, args, stdin=stdin, stdout=stdout)
        if kind == KIND_TEMPLATE:
            return _guide_templates(error, args, stdin=stdin, stdout=stdout)
    except (EOFError, ValueError, Blocked, OSError, ImportError):
        return None
    return None


def _decision_kind(error: DecisionRequired, args: argparse.Namespace) -> str:
    """从决策元数据或原因文本推导决策类型。

    Args:
        error: 决策异常。
        args: 已解析参数，用于兜底推导。

    Returns:
        ``tools`` / ``template``；无法识别时为空字符串。
    """
    declared = error.data.get("kind")
    if isinstance(declared, str) and declared.strip().lower() in KINDS:
        return declared.strip().lower()
    reason = str(error)
    for prefix, kind in REASON_KINDS:
        if reason.startswith(prefix):
            return kind
    operation = getattr(args, "operation", None)
    if operation in ("install", "update"):
        return KIND_TOOLS
    if operation == "init":
        return KIND_TEMPLATE
    return ""


def _guide_tools(
    error: DecisionRequired,
    args: argparse.Namespace,
    *,
    stdin: TextIO,
    stdout: TextIO,
) -> argparse.Namespace | None:
    """引导工具与 agent 两个参数。

    Args:
        error: 决策异常，携带工具候选或在原因文本中列出。
        args: 已解析参数。
        stdin: 交互输入流。
        stdout: 交互提示输出流。

    Returns:
        写入 ``tools`` / ``agent`` 的参数副本。

    Raises:
        EOFError: 输入提前结束。
        ValueError: 用户输入无法解析为候选。
        Blocked: agent 声明读取失败。
        OSError: 候选文件不可读。
        ImportError: agent 声明解析依赖不可用。
    """
    tools = _tool_choices(error)
    if not tools:
        return None
    _print_choices(stdout, PROMPT_TOOLS, tools)
    selected_tools = _select(_read_line(stdin), tools, multi=True)
    agents = _agent_choices(args)
    _print_choices(stdout, PROMPT_AGENT, agents)
    selected_agents = _select(_read_line(stdin), agents, multi=True) if agents else []
    patched = copy.copy(args)
    patched.tools = ",".join(selected_tools)
    if not selected_agents or set(selected_agents) == set(agents):
        patched.agent = None
    else:
        patched.agent = ",".join(selected_agents)
    return patched


def _guide_templates(
    error: DecisionRequired,
    args: argparse.Namespace,
    *,
    stdin: TextIO,
    stdout: TextIO,
) -> argparse.Namespace | None:
    """引导缺失类别的模板，并写入 flow-state 锁定。

    Args:
        error: 决策异常，携带候选清单与缺失类别。
        args: 已解析参数。
        stdin: 交互输入流。
        stdout: 交互提示输出流。

    Returns:
        写入 ``template`` 列表的参数副本；无可引导候选时返回 None。

    Raises:
        EOFError: 输入提前结束。
        ValueError: 用户输入无法解析为候选。
        Blocked: flow-state 损坏或写入失败。
        OSError: 锁定文件不可读写。
    """
    missing = _missing_template_kinds(error.data)
    if not missing:
        return None
    workspace = _workspace(args)
    doc_path = _doc_path(error.data)
    values = list(_existing_templates(args))
    for kind in missing:
        locked = flow_state.read(workspace, kind, doc_path=doc_path)
        if locked is not None:
            label = locked
        else:
            labels = _template_choices(error.data, kind)
            if not labels:
                return None
            _print_template_choices(stdout, error.data, kind, labels)
            label = _select(_read_line(stdin), labels, multi=False)[0]
            flow_state.lock(workspace, kind, label, doc_path=doc_path)
        values.append(kind + ":" + label)
    patched = copy.copy(args)
    patched.template = values
    return patched


def _tool_choices(error: DecisionRequired) -> list[str]:
    """从决策元数据或原因文本提取工具候选。

    Args:
        error: 决策异常。

    Returns:
        工具名列表（去重保序）。
    """
    declared = error.data.get("choices")
    if isinstance(declared, Sequence) and not isinstance(declared, str):
        return list(
            dict.fromkeys(str(item).strip() for item in declared if str(item).strip())
        )
    reason = str(error)
    prefix = REASON_KINDS[0][0] + ":"
    if reason.startswith(prefix):
        return [
            item.strip() for item in reason[len(prefix) :].split(",") if item.strip()
        ]
    return []


def _agent_choices(args: argparse.Namespace) -> list[str]:
    """读取发布包内声明的 agent 名。

    Args:
        args: 已解析参数，``package`` 可指向发布包根。

    Returns:
        header-spec 声明顺序的 agent 名列表。
    """
    import adapters  # 延迟导入：读取 header-spec 需要 .venv 内的第三方包

    package = getattr(args, "package", None)
    root = Path(package).resolve() if package else SRC_ROOT
    spec_path = root / "agents" / "header-spec.yaml"
    if not spec_path.is_file():
        spec_path = SRC_ROOT / "agents" / "header-spec.yaml"
    return adapters.declared_agents(adapters.load_header_spec(spec_path))


def _missing_template_kinds(data: Mapping[str, Any]) -> list[str]:
    """取需要引导的模板类别。

    Args:
        data: 决策元数据。

    Returns:
        已登记且需要选择的类别列表（prd / dev）。
    """
    raw = data.get("missing")
    if isinstance(raw, Sequence) and not isinstance(raw, str):
        values = [str(item).strip().lower() for item in raw]
    else:
        choices = data.get("choices")
        values = list(choices) if isinstance(choices, Mapping) else []
    return [kind for kind in TEMPLATE_KINDS if kind in values]


def _template_choices(data: Mapping[str, Any], kind: str) -> list[str]:
    """取某类别的去重模板候选取值。

    Args:
        data: 决策元数据。
        kind: 模板类别。

    Returns:
        ``名称@版本`` 列表。
    """
    choices = data.get("choices")
    if isinstance(choices, Mapping):
        values = choices.get(kind)
        if isinstance(values, Sequence) and not isinstance(values, str):
            return list(
                dict.fromkeys(str(item).strip() for item in values if str(item).strip())
            )
    candidates = data.get("candidates")
    if not isinstance(candidates, Mapping):
        return []
    labels: list[str] = []
    for item in candidates.get(kind) or []:
        if isinstance(item, Mapping):
            label = str(item.get("name", "")) + "@" + str(item.get("version", ""))
        else:
            label = str(item)
        if label.strip("@") and label not in labels:
            labels.append(label)
    return labels


def _candidate_path(data: Mapping[str, Any], kind: str, label: str) -> str | None:
    """返回候选模板的路径说明。

    Args:
        data: 决策元数据。
        kind: 模板类别。
        label: ``名称@版本`` 标签。

    Returns:
        模板绝对路径；没有路径信息时为 None。
    """
    candidates = data.get("candidates")
    if not isinstance(candidates, Mapping):
        return None
    for item in candidates.get(kind) or []:
        if not isinstance(item, Mapping):
            continue
        candidate_label = str(item.get("name", "")) + "@" + str(item.get("version", ""))
        if candidate_label == label:
            path = item.get("path")
            return str(path) if path is not None else None
    return None


def _print_template_choices(
    stdout: TextIO, data: Mapping[str, Any], kind: str, labels: Sequence[str]
) -> None:
    """打印一次模板候选清单。

    Args:
        stdout: 提示输出流。
        data: 决策元数据。
        kind: 模板类别。
        labels: 候选取值列表。
    """
    stdout.write(PROMPT_TEMPLATE.format(kind=kind) + "\n")
    for index, label in enumerate(labels, FIRST_INDEX):
        path = _candidate_path(data, kind, label)
        display = label + "（" + path + "）" if path else label
        stdout.write("  " + str(index) + ". " + display + "\n")


def _existing_templates(args: argparse.Namespace) -> tuple[str, ...]:
    """展平已解析的统一模板参数。

    Args:
        args: 已解析参数。

    Returns:
        非空模板选择项元组。
    """
    declared = getattr(args, "template", None)
    if declared is None:
        return ()
    if isinstance(declared, str):
        return (declared,) if declared.strip() else ()
    return tuple(str(item).strip() for item in declared if str(item).strip())


def _workspace(args: argparse.Namespace) -> Path:
    """解析工作区路径。

    Args:
        args: 已解析参数。

    Returns:
        工作区绝对路径。
    """
    declared = getattr(args, "workspace", None)
    return Path(declared).resolve() if declared else Path.cwd().resolve()


def _doc_path(data: Mapping[str, Any]) -> Path | None:
    """取决策元数据中的流程文档目录。

    Args:
        data: 决策元数据。

    Returns:
        显式文档目录；未提供时为 None。
    """
    project = data.get("project")
    return Path(str(project)).resolve() if project is not None else None


def _print_choices(stdout: TextIO, prompt: str, choices: Sequence[str]) -> None:
    """打印候选清单，每项只出现一次。

    Args:
        stdout: 提示输出流。
        prompt: 提示首行。
        choices: 候选项。
    """
    stdout.write(prompt + "\n")
    for index, choice in enumerate(choices, FIRST_INDEX):
        stdout.write("  " + str(index) + ". " + choice + "\n")


def _read_line(stdin: TextIO) -> str:
    """读取一行输入，EOF 交由调用方回退。

    Args:
        stdin: 交互输入流。

    Returns:
        去掉首尾空白的输入文本。

    Raises:
        EOFError: 输入已结束。
    """
    line = stdin.readline()
    if line == "":
        raise EOFError("tty_guide_input_closed")
    return line.strip()


def _select(raw: str, choices: Sequence[str], *, multi: bool) -> list[str]:
    """把用户输入解析为候选项。

    Args:
        raw: 原始输入。
        choices: 候选项。
        multi: 是否允许多选；空输入时多选返回全部、单选返回首项。

    Returns:
        命中的候选项（去重保序）。

    Raises:
        ValueError: 候选项为空、输入越界或无法匹配。
    """
    if not choices:
        raise ValueError("tty_guide_no_choices")
    tokens = [token for token in SELECTION_SEPARATOR.split(raw.strip()) if token]
    if not tokens:
        values = list(choices) if multi else [choices[0]]
    else:
        values = []
        for token in tokens:
            value = _resolve_token(token, choices)
            if value is None:
                raise ValueError("tty_guide_unknown_choice: " + token)
            if value not in values:
                values.append(value)
    return values


def _resolve_token(token: str, choices: Sequence[str]) -> str | None:
    """把单个输入词解析为候选项。

    Args:
        token: 序号或名称片段。
        choices: 候选项。

    Returns:
        命中的候选项；无唯一命中时为 None。
    """
    if token.isdigit():
        index = int(token)
        if FIRST_INDEX <= index <= len(choices):
            return choices[index - FIRST_INDEX]
        return None
    lowered = token.casefold()
    exact = [item for item in choices if item.casefold() == lowered]
    if exact:
        return exact[0]
    prefixed = [item for item in choices if item.casefold().startswith(lowered)]
    return prefixed[0] if len(prefixed) == 1 else None
