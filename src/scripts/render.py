"""输出渲染与分流：在 JSON 协议与 human 摘要之间按 TTY 与显式开关选择。

设计口径（plan 功能 B）：
- 非 TTY 恒输出单行 JSON，保持 v1 输出契约 ``schemaVersion/operation/status/
  reasonCodes/data`` 不变，存量测试可继续 ``json.loads(stdout)``；
- TTY 且未指定 ``--json`` 时输出 human 摘要，``--verbose`` 展开文件明细；
- 环境变量 ``ZMCPZ_HARNESS_FORCE_JSON`` / ``NO_COLOR`` 提供强制 JSON 的逃生口，
  便于 CI 伪终端与无彩色终端使用。

本模块只负责呈现，不判定业务结果；所有入参均由 harness.py 传入。
"""

from __future__ import annotations

import json
import os
import sys
from collections.abc import Mapping, Sequence
from typing import Any, TextIO

SCHEMA_VERSION = 1

MODE_AUTO = "auto"
MODE_JSON = "json"
MODE_HUMAN = "human"
RENDER_MODES = (MODE_AUTO, MODE_JSON, MODE_HUMAN)

FORCE_JSON_ENV = "ZMCPZ_HARNESS_FORCE_JSON"
NO_COLOR_ENV = "NO_COLOR"
TRUTHY_VALUES = frozenset({"1", "true", "yes", "on"})

STATUS_PASSED = "passed"
STATUS_BLOCKED = "blocked"
STATUS_INCOMPLETE = "incomplete"

CHECK_MARK = "\u2714"
CROSS_MARK = "\u2718"

FILE_SECTIONS = ("write", "unchanged", "remove", "preserve")
FILE_LABELS = {
    "write": "写入",
    "unchanged": "未变",
    "remove": "删除",
    "preserve": "保留",
}
GENERIC_KEYS = (
    "version",
    "previousVersion",
    "mode",
    "base",
    "backup",
    "unchanged",
    "dryRun",
    "effective",
    "source",
    "unique",
    "reserved",
)


def is_tty(stream: TextIO | None = None) -> bool:
    """判断输出流是否为交互式终端。

    Args:
        stream: 待判断的文本流；缺省为 ``sys.stdout``。

    Returns:
        终端返回 True；非终端或无 ``isatty`` 能力时返回 False。
    """
    target = sys.stdout if stream is None else stream
    detector = getattr(target, "isatty", None)
    if detector is None:
        return False
    try:
        return bool(detector())
    except (OSError, ValueError):
        return False


def _force_json(env: Mapping[str, str]) -> bool:
    """判断环境变量是否要求强制 JSON 输出。

    Args:
        env: 环境变量映射（测试可注入字典）。

    Returns:
        显式强制 JSON 时返回 True。
    """
    flag = env.get(FORCE_JSON_ENV, "").strip().lower()
    return flag in TRUTHY_VALUES or NO_COLOR_ENV in env


def resolve_mode(mode: str, *, tty: bool, env: Mapping[str, str]) -> str:
    """把请求模式与运行环境解析为最终渲染模式。

    Args:
        mode: 请求模式，取 ``auto`` / ``json`` / ``human``。
        tty: 输出流是否为终端。
        env: 环境变量映射。

    Returns:
        ``json`` 或 ``human``。

    Raises:
        ValueError: 传入了未登记的模式。
    """
    if mode not in RENDER_MODES:
        raise ValueError("unsupported_render_mode: " + mode)
    if _force_json(env):
        return MODE_JSON
    if mode == MODE_AUTO:
        return MODE_HUMAN if tty else MODE_JSON
    return mode


def render_json(
    operation: str,
    status: str,
    reason_codes: Sequence[str],
    data: Mapping[str, Any],
) -> str:
    """渲染 v1 单行 JSON 协议。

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
            "reasonCodes": list(reason_codes),
            "data": dict(data),
        },
        ensure_ascii=False,
    )


def _short(value: object) -> str:
    """把结果值压成单行短文本，供 human 摘要使用。

    Args:
        value: 任意结果值。

    Returns:
        不含换行的文本；空值统一为 ``-``。
    """
    if value is None or value == "":
        return "-"
    if isinstance(value, bool):
        return "是" if value else "否"
    if isinstance(value, (list, tuple)):
        if not value:
            return "-"
        return ", ".join(_short(item) for item in value)
    if isinstance(value, Mapping):
        return ", ".join(key + "=" + _short(item) for key, item in value.items())
    return " ".join(str(value).split())


def _file_lines(data: Mapping[str, Any], *, verbose: bool) -> list[str]:
    """渲染文件计数与 verbose 明细。

    Args:
        data: 结果数据；``files`` 可为分节字典或普通列表。
        verbose: 是否展开逐项明细。

    Returns:
        摘要行列表；分节字典全为空时（基地只存状态、不再落盘代码）不输出文件行。
    """
    files = data.get("files")
    if files is None:
        return []
    if isinstance(files, Mapping):
        if not any(files.get(key) for key in FILE_SECTIONS):
            return []
        parts = [
            FILE_LABELS[key] + " " + str(len(files.get(key) or []))
            for key in FILE_SECTIONS
            if files.get(key) is not None
        ]
        lines = ["文件：" + " / ".join(parts)] if parts else []
        if verbose:
            for key in FILE_SECTIONS:
                for name in files.get(key) or []:
                    lines.append("  " + FILE_LABELS[key] + " " + _short(name))
        return lines
    if isinstance(files, (list, tuple)):
        lines = ["文件：" + str(len(files))]
        if verbose:
            lines.extend("  " + _short(name) for name in files)
        return lines
    return ["文件：" + _short(files)]


def _data_lines(
    operation: str, data: Mapping[str, Any], *, verbose: bool
) -> list[str]:
    """渲染成功结果的正文行。

    Args:
        operation: 操作名。
        data: 结果数据。
        verbose: 是否展开文件明细。

    Returns:
        摘要行列表。
    """
    lines: list[str] = []
    hint = data.get("hint")
    if isinstance(hint, str) and hint:
        lines.append("提示：" + hint)
    if operation == "component" and "component" in data:
        lines.append("目录组件：" + _short(data["component"]))
    tools = data.get("tools")
    if tools is not None:
        lines.append("工具：" + str(len(tools)) + "（" + _short(tools) + "）")
    agents = data.get("agents")
    if agents is not None:
        lines.append("成品：" + str(len(agents)))
    lines.extend(_file_lines(data, verbose=verbose))
    for key in GENERIC_KEYS:
        if key not in data or key == "files":
            continue
        value = data[key]
        if key in ("unchanged", "dryRun", "unique", "reserved") and not value:
            continue
        label = {
            "version": "版本",
            "previousVersion": "前版本",
            "mode": "模式",
            "base": "基地",
            "backup": "备份",
            "unchanged": "幂等",
            "dryRun": "仅计划",
            "effective": "有效值",
            "source": "来源",
            "unique": "唯一候选",
            "reserved": "已预留",
        }[key]
        lines.append(label + "：" + _short(value))
    return lines


def human_summary(
    operation: str,
    status: str,
    reason_codes: Sequence[str],
    data: Mapping[str, Any],
    *,
    verbose: bool = False,
) -> str:
    """渲染多行 human 摘要。

    Args:
        operation: 操作名。
        status: ``passed`` / ``blocked`` / ``incomplete``。
        reason_codes: 阻断或异常原因码清单。
        data: 结果数据。
        verbose: 是否展开文件明细。

    Returns:
        人类可读摘要文本（不含末尾换行）。
    """
    if status == STATUS_PASSED:
        lines = [CHECK_MARK + " " + operation + " 完成"]
        lines.extend(_data_lines(operation, data, verbose=verbose))
        return "\n".join(lines)
    label = "阻断" if status == STATUS_BLOCKED else "未完成"
    head = CROSS_MARK + " " + operation + " " + label
    if reason_codes:
        head += "：" + ", ".join(reason_codes)
    lines = [head]
    hint = data.get("hint")
    if isinstance(hint, str) and hint:
        lines.append("提示：" + hint)
    return "\n".join(lines)


def render_result(
    operation: str,
    status: str,
    reason_codes: Sequence[str],
    data: Mapping[str, Any],
    *,
    mode: str = MODE_AUTO,
    verbose: bool = False,
    stream: TextIO | None = None,
    env: Mapping[str, str] | None = None,
) -> str:
    """按模式渲染最终结果（JSON 或 human 摘要）。

    Args:
        operation: 操作名。
        status: ``passed`` / ``blocked`` / ``incomplete``。
        reason_codes: 阻断或异常原因码清单。
        data: 结果数据。
        mode: ``auto`` / ``json`` / ``human``。
        verbose: 是否展开文件明细（仅 human 生效）。
        stream: 用于 TTY 判断的流；缺省为 ``sys.stdout``。
        env: 环境变量映射；缺省为 ``os.environ``。

    Returns:
        最终输出文本；JSON 恒为单行。

    Raises:
        ValueError: 传入了未登记的模式。
    """
    environment = os.environ if env is None else env
    resolved = resolve_mode(mode, tty=is_tty(stream), env=environment)
    if resolved == MODE_JSON:
        return render_json(operation, status, reason_codes, data)
    return human_summary(operation, status, reason_codes, data, verbose=verbose)
