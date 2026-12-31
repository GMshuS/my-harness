"""三通道日志：stdout 只承载结果契约，stderr 打人类可读进度，文件写完整 JSONL。

设计口径（plan 功能 G / D15 / D19 / D20）：
- 每行 JSONL 固定 ``{ts, level, run, op, phase, path, sha, status, durationMs}`` 九字段；
  ``run`` 为运行 id，与日志文件名 ``<operation>-<run-id>.jsonl`` 一致；
- 日志文件位于 ``<用户级根>/.my-harness/logs/``，多个运行按 run-id 隔离；
- ``--log-level`` 同时控制 stderr 与文件阈值，默认 info；不引入 ``--quiet``；
- 进度信息每阶段一行、不逐文件刷；写 stderr 时优先 UTF-8 字节流，兼容 Windows GBK 控制台；
- 路径与状态文本中的 ``key=值`` 敏感片段（口令 / 令牌 / 密钥）统一脱敏后再落盘。

本模块纯标准库实现，系统 Python 即可加载，不参与业务判定。
"""

from __future__ import annotations

import json
import os
import re
import sys
import uuid
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, TextIO

BASE_DIR_NAME = ".my-harness"
LOGS_DIR_NAME = "logs"
HOME_ENV = "MY_HARNESS_HOME"

DEFAULT_LEVEL = "info"
LEVELS: dict[str, int] = {"debug": 10, "info": 20, "warn": 30, "error": 40}
RUN_ID_LENGTH = 8
DEFAULT_STATUS = "ok"

LOG_FIELDS = (
    "ts",
    "level",
    "run",
    "op",
    "phase",
    "path",
    "sha",
    "status",
    "durationMs",
)

# 敏感键 = 值（URL query / kv 文本）中的值一律替换为掩码。
SENSITIVE_PATTERN = re.compile(
    r"(?i)\b(password|passwd|token|secret|api[_-]?key|credential)\s*=\s*[^\s,;]+"
)
MASKED_VALUE = "\\1=***"


@dataclass(frozen=True)
class RunContext:
    """一次运行的日志上下文。

    Attributes:
        run: 运行 id，与日志文件名中的 run-id 一致。
        operation: 子命令名。
        log_path: JSONL 文件绝对路径。
        level: 最低落盘 / stderr 级别。
    """

    run: str
    operation: str
    log_path: Path
    level: str

    def __repr__(self) -> str:
        """返回便于日志排查的摘要（不泄露完整路径以外的信息）。"""
        return (
            "RunContext(run="
            + self.run
            + ", op="
            + self.operation
            + ", level="
            + self.level
            + ")"
        )


def logs_dir(base: Path | str | None = None) -> Path:
    """返回结构化日志根目录。

    Args:
        base: 用户级基地目录（含 ``.my-harness``）；为空时按环境变量解析。

    Returns:
        ``<基地>/logs`` 路径（未创建）。
    """
    if base is not None:
        return Path(base) / LOGS_DIR_NAME
    override = os.environ.get(HOME_ENV)
    root = Path(override) if override else Path.home()
    return (root / BASE_DIR_NAME / LOGS_DIR_NAME).resolve()


def new_run(
    operation: str,
    *,
    base: Path | str | None = None,
    level: str = DEFAULT_LEVEL,
    run_id: str | None = None,
) -> RunContext:
    """创建一次运行上下文并推导日志文件名。

    Args:
        operation: 子命令名（用于文件名前缀与 ``op`` 字段）。
        base: 用户级基地目录；为空时按环境变量解析。
        level: 最低级别，取 ``debug`` / ``info`` / ``warn`` / ``error``。
        run_id: 显式运行 id；缺省为随机十六进制串。

    Returns:
        新建的 ``RunContext``；此时尚未创建日志目录或文件。

    Raises:
        ValueError: 传入了未登记的级别。
    """
    normalized = level.strip().lower()
    if normalized not in LEVELS:
        raise ValueError("unsupported_log_level: " + level)
    identifier = run_id or uuid.uuid4().hex[:RUN_ID_LENGTH]
    log_path = logs_dir(base) / (operation + "-" + identifier + ".jsonl")
    return RunContext(identifier, operation, log_path, normalized)


def mask_secrets(text: str) -> str:
    """把文本中 ``敏感键=值`` 片段的值替换为掩码。

    Args:
        text: 可能被写入日志的原始文本。

    Returns:
        已脱敏文本；无敏感片段时原样返回。
    """
    return SENSITIVE_PATTERN.sub(MASKED_VALUE, text)


def event(
    context: RunContext,
    phase: str,
    *,
    path: str | Path | None = None,
    sha: str | None = None,
    status: str = DEFAULT_STATUS,
    level: str = DEFAULT_LEVEL,
    duration_ms: int = 0,
    stream: TextIO | None = None,
) -> dict[str, Any]:
    """记录一个阶段事件：写一行 JSONL，并按阈值输出一行 stderr 进度。

    Args:
        context: 运行上下文。
        phase: 阶段名（如 ``validate_package`` / ``assemble``）。
        path: 该阶段涉及的产物路径；写入前脱敏。
        sha: 产物摘要（可选）。
        status: 阶段结果（``ok`` / ``blocked`` 等）；写入前脱敏。
        level: 事件级别。
        duration_ms: 阶段耗时毫秒数。
        stream: stderr 替身；缺省为 ``sys.stderr``。

    Returns:
        落盘的记录字典；级别低于阈值时返回空字典且无任何副作用。

    Raises:
        ValueError: 事件级别未登记。
        OSError: 日志文件不可写。
    """
    normalized = level.strip().lower()
    if normalized not in LEVELS:
        raise ValueError("unsupported_log_level: " + level)
    if LEVELS[normalized] < LEVELS[context.level]:
        return {}
    record: dict[str, Any] = {
        "ts": datetime.now().astimezone().isoformat(timespec="milliseconds"),
        "level": normalized,
        "run": context.run,
        "op": context.operation,
        "phase": phase,
        "path": mask_secrets(str(path)) if path is not None else None,
        "sha": sha,
        "status": mask_secrets(status if isinstance(status, str) else str(status)),
        "durationMs": duration_ms,
    }
    context.log_path.parent.mkdir(parents=True, exist_ok=True)
    line = json.dumps(record, ensure_ascii=False)
    with context.log_path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(line + "\n")
    _write_stderr(_progress_line(record), sys.stderr if stream is None else stream)
    return record


def _progress_line(record: dict[str, Any]) -> str:
    """把结构化记录渲染成单行人类可读进度。

    Args:
        record: ``event`` 生成的记录。

    Returns:
        ``[run] phase status path (Nms)`` 形式的单行文本。
    """
    parts = [
        "[" + str(record["run"]) + "]",
        str(record["phase"]),
        str(record["status"]),
    ]
    if record["path"]:
        parts.append(str(record["path"]))
    parts.append("(" + str(record["durationMs"]) + "ms)")
    return " ".join(parts)


def _write_stderr(line: str, stream: TextIO) -> None:
    """写 stderr：优先 UTF-8 字节流，兼容 Windows GBK 控制台与 StringIO 替身。

    Args:
        line: 不含末尾换行的进度文本。
        stream: 目标流。

    Raises:
        OSError: 流不可写。
    """
    buffer = getattr(stream, "buffer", None)
    if buffer is not None:
        buffer.write((line + "\n").encode("utf-8", errors="replace"))
        buffer.flush()
        return
    stream.write(line + "\n")
    stream.flush()


def read_events(context: RunContext) -> list[dict[str, Any]]:
    """读取一次运行的全部结构化日志（供 doctor 与测试核对字段）。

    Args:
        context: 运行上下文。

    Returns:
        逐行解析后的记录列表；文件不存在时返回空列表。

    Raises:
        OSError: 文件不可读。
    """
    if not context.log_path.is_file():
        return []
    return [
        json.loads(line)
        for line in context.log_path.read_text(encoding="utf-8").splitlines()
        if line.strip()
    ]
