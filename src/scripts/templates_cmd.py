"""模板查询命令：按 flow > project > global 优先级解析模板有效值与候选。

数据口径（plan 功能 E）：
- ``schema.yaml.templates`` 为项目级默认，由 init 写入；本模块只读，不写项目配置；
- ``flow-state`` 为单次流程锁定值，由 ``flow_state`` 模块写一次、后续只读；本模块
  读取或接收 ``flow_choice`` 锁定值，优先级最高；
- ``test`` 类别恒为「已预留、当前无模板」：不列候选、不读项目声明、绝不写
  ``schema.yaml.templates.test``。

候选元信息复用 init 的模板扫描，保证 init 与 templates 看到同一份模板库。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

import flow_state
from common import Blocked

TEMPLATE_KINDS = ("prd", "dev", "test")
SELECTABLE_KINDS = ("prd", "dev")

SOURCE_FLOW = "flow"
SOURCE_PROJECT = "project"
SOURCE_GLOBAL = "global"
SOURCE_NONE = "none"

PROJECT_DIR_NAME = "zmcpz-harness"
SCHEMA_TARGET = "schema.yaml"
TEMPLATES_DIR_NAME = "templates"

TEMPLATES_HEADER = re.compile(r"^(?P<indent>[ \t]*)templates:[ \t]*$")
TEMPLATE_ENTRY = re.compile(
    r"^(?P<indent>[ \t]*)(?P<key>prd|dev|test):[ \t]*(?P<value>.*?)[ \t]*$"
)
NULL_TOKENS = frozenset({"", "null", "~"})


def _project_templates(workspace: Path) -> dict[str, str | None]:
    """只读解析项目 ``schema.yaml`` 的 ``templates`` 段。

    Args:
        workspace: 项目工作区根目录。

    Returns:
        ``{类别: 名称@版本 或 None}``；schema.yaml 缺失或无 templates 段时全为 None。

    Raises:
        Blocked: 模板值既不是字符串也不是 null。
        OSError: schema.yaml 不可读。
    """
    schema = Path(workspace) / PROJECT_DIR_NAME / SCHEMA_TARGET
    result: dict[str, str | None] = {kind: None for kind in TEMPLATE_KINDS}
    if not schema.is_file():
        return result
    lines = schema.read_text(encoding="utf-8-sig").splitlines()
    header_index: int | None = None
    header_indent = ""
    for index, line in enumerate(lines):
        match = TEMPLATES_HEADER.match(line)
        if match is not None:
            header_index = index
            header_indent = match.group("indent")
            break
    if header_index is None:
        return result
    for line in lines[header_index + 1 :]:
        if not line.strip() or line.lstrip().startswith("#"):
            continue
        indent = line[: len(line) - len(line.lstrip())]
        if len(indent) <= len(header_indent):
            break
        match = TEMPLATE_ENTRY.match(line)
        if match is None:
            continue
        key = match.group("key")
        raw = match.group("value").strip()
        if raw in NULL_TOKENS:
            result[key] = None
            continue
        if len(raw) >= 2 and raw[0] == raw[-1] and raw[0] in ("'", '"'):
            result[key] = raw[1:-1]
            continue
        raise Blocked("invalid_project_template: " + key + ":" + raw)
    return result


def _candidates(package: Path, kind: str) -> list[dict[str, str]]:
    """读取发布包内某类别的模板候选。

    Args:
        package: 发布包根目录。
        kind: 模板类别（``prd`` / ``dev``）。

    Returns:
        候选元信息列表（按模板文件名排序）。

    Raises:
        Blocked: 模板 frontmatter 非法。
        OSError: 模板文件不可读。
    """
    import init  # 延迟导入：与 init 共用同一份模板扫描口径

    return init._template_candidates(Path(package))[kind]


def query(
    kind: str,
    workspace: Path,
    package: Path,
    flow_choice: str | None = None,
    *,
    flow_state_dir: Path | str | None = None,
) -> dict[str, Any]:
    """按 flow > project > global 优先级解析模板查询结果。

    Args:
        kind: 模板类别，取 ``prd`` / ``dev`` / ``test``。
        workspace: 项目工作区根目录。
        package: 发布包根目录（提供模板库）。
        flow_choice: 显式给定的 flow-state 锁定值；为空时自动读取该流程的锁定文件。
        flow_state_dir: 锁定文件所在目录；缺省为 ``<workspace>/zmcpz-harness``。

    Returns:
        ``{kind, effective, source, candidates, unique}``；test 类别附
        ``reserved=True`` 且候选为空。

    Raises:
        Blocked: 类别未知、项目级模板声明非法或锁定文件损坏。
    """
    if kind not in TEMPLATE_KINDS:
        raise Blocked("unknown_template_kind: " + str(kind))
    if kind not in SELECTABLE_KINDS:
        return {
            "kind": kind,
            "effective": None,
            "source": SOURCE_NONE,
            "candidates": [],
            "unique": False,
            "reserved": True,
        }

    # flow-state 只在 dev / prd 两个流程有意义；显式 flow_choice 优先于文件内容。
    if flow_choice is None and kind in flow_state.FLOW_STATES:
        flow_choice = flow_state.read(workspace, kind, doc_path=flow_state_dir)
    candidates = _candidates(package, kind)
    unique = len(candidates) == 1
    effective: str | None = None
    source = SOURCE_NONE
    if unique:
        only = candidates[0]
        effective = only["name"] + "@" + only["version"]
        source = SOURCE_GLOBAL
    project_value = _project_templates(workspace).get(kind)
    if project_value is not None:
        effective = project_value
        source = SOURCE_PROJECT
    if flow_choice:
        effective = flow_choice
        source = SOURCE_FLOW
    return {
        "kind": kind,
        "effective": effective,
        "source": source,
        "candidates": candidates,
        "unique": unique,
    }
