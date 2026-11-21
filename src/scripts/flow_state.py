"""流程级模板锁定（flow-state）：单次流程选择写一次，后续只读。

设计口径（plan 功能 E / D7 / D11）：
- ``schema.yaml.templates`` 是项目级默认，由 ``init`` 写入、可被多次流程复用；
- ``<flow>-flow-state.json`` 是单次流程锁定值，命名与 dev-flow / prd-flow 一致，
  首次选择写入后不再改写，避免 dev-design 等角色重复询问同一模板；
- 本模块只读写锁定文件，不解析模板候选、不改项目级默认，优先级由
  ``templates_cmd.query`` 统一裁决（flow > project > global）。

默认路径为 ``<workspace>/zmcpz-harness/<flow>-flow-state.json``，与 schema.yaml 同目录；
需要对齐既有 ``$DOC_PATH`` 约定的调用方可通过 ``doc_path`` 显式覆盖。
"""

from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Any

from common import Blocked, save

FLOW_STATES = ("dev", "prd")
FLOW_STATE_SUFFIX = "-flow-state.json"
FLOW_STATE_SCHEMA = "flow-state/v1"

PROJECT_DIR_NAME = "zmcpz-harness"
TEMPLATE_FIELD = "template"


def state_name(flow: str) -> str:
    """返回某流程的锁定文件名。

    Args:
        flow: 流程名（``dev`` / ``prd``）。

    Returns:
        ``<flow>-flow-state.json`` 文件名。

    Raises:
        Blocked: 流程名未登记。
    """
    _validate_flow(flow)
    return flow + FLOW_STATE_SUFFIX


def state_path(
    workspace: Path | str, flow: str, *, doc_path: Path | str | None = None
) -> Path:
    """返回锁定文件绝对路径。

    Args:
        workspace: 项目工作区根目录。
        flow: 流程名（``dev`` / ``prd``）。
        doc_path: 显式的流程文档目录；给定时优先于 ``<workspace>/zmcpz-harness``。

    Returns:
        锁定文件路径（未创建）。

    Raises:
        Blocked: 流程名未登记。
    """
    name = state_name(flow)
    root = (
        Path(doc_path) if doc_path is not None else Path(workspace) / PROJECT_DIR_NAME
    )
    return Path(root).resolve() / name


def read(
    workspace: Path | str, flow: str, *, doc_path: Path | str | None = None
) -> str | None:
    """读取已锁定的模板值；未锁定返回 None。

    Args:
        workspace: 项目工作区根目录。
        flow: 流程名（``dev`` / ``prd``）。
        doc_path: 显式的流程文档目录。

    Returns:
        锁定的 ``名称@版本``；文件不存在时为 None。

    Raises:
        Blocked: 锁定文件 JSON 损坏、结构不符或模板值非法。
        OSError: 文件不可读。
    """
    document = _read_document(state_path(workspace, flow, doc_path=doc_path))
    if document is None:
        return None
    return str(document[TEMPLATE_FIELD])


def lock(
    workspace: Path | str,
    flow: str,
    template: str,
    *,
    doc_path: Path | str | None = None,
) -> str:
    """写入流程锁定值；首次写入生效，后续调用只读返回既有值。

    Args:
        workspace: 项目工作区根目录。
        flow: 流程名（``dev`` / ``prd``）。
        template: 待锁定的 ``名称@版本``。
        doc_path: 显式的流程文档目录。

    Returns:
        实际生效的锁定值：首次为 ``template``，其后为文件中已有值。

    Raises:
        Blocked: 流程名未登记、模板值为空，或既有锁定文件损坏。
        OSError: 写入失败。
    """
    if not isinstance(template, str) or not template.strip():
        raise Blocked("invalid_flow_template: " + str(template))
    path = state_path(workspace, flow, doc_path=doc_path)
    existing = _read_document(path)
    if existing is not None:
        return str(existing[TEMPLATE_FIELD])
    document: dict[str, Any] = {
        "schema": FLOW_STATE_SCHEMA,
        "flow": flow,
        TEMPLATE_FIELD: template.strip(),
        "lockedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    save(path, document)
    return str(document[TEMPLATE_FIELD])


def _validate_flow(flow: str) -> None:
    """校验流程名已登记。

    Args:
        flow: 流程名。

    Raises:
        Blocked: 流程名不在 ``FLOW_STATES`` 内。
    """
    if flow not in FLOW_STATES:
        raise Blocked("unknown_flow: " + str(flow))


def _read_document(path: Path) -> dict[str, Any] | None:
    """读取并校验锁定文件；文件不存在返回 None。

    Args:
        path: 锁定文件路径。

    Returns:
        已校验的文档；文件不存在时为 None。

    Raises:
        Blocked: JSON 损坏、schema 不符、flow 非法或模板字段为空。
        OSError: 文件不可读。
    """
    if not path.is_file():
        return None
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise Blocked("damaged_flow_state: " + str(path)) from error
    if not isinstance(document, dict):
        raise Blocked("damaged_flow_state: " + str(path))
    if document.get("schema") != FLOW_STATE_SCHEMA:
        raise Blocked("damaged_flow_state: " + str(path) + ": schema")
    if document.get("flow") not in FLOW_STATES:
        raise Blocked("damaged_flow_state: " + str(path) + ": flow")
    template = document.get(TEMPLATE_FIELD)
    if not isinstance(template, str) or not template.strip():
        raise Blocked("damaged_flow_state: " + str(path) + ": template")
    return document
