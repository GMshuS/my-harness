"""模板查询命令：按 project > global 优先级解析模板有效值、候选与命中路径。

数据口径（plan 功能 E）：
- ``schema.yaml.templates`` 为项目级默认，由 init 写入；本模块只读，不写项目配置；
- 发布包 ``templates/<类别>/`` 为全局模板库；仅当候选唯一且项目未声明时生效；
- 不再读取 flow-state：单次流程的模板选择由 agent 正文「第 0 步解析一次并记下
  effectivePath，落笔前再加载全文」约束，工具层只做无状态解析；
- ``test`` 类别恒为「已预留、当前无模板」：不列候选、不读项目声明、绝不写
  ``schema.yaml.templates.test``。

``effectivePath`` 为命中模板的绝对路径（找不到对应候选时为 null，并在
``warnings`` 说明），供 agent 正文在落笔前加载全文；候选元信息复用 init 的模板
扫描，保证 init 与 templates 看到同一份模板库。
"""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any

from common import Blocked

TEMPLATE_KINDS = ("prd", "dev", "spec", "test")
SELECTABLE_KINDS = ("prd", "dev", "spec")

SOURCE_PROJECT = "project"
SOURCE_GLOBAL = "global"
SOURCE_NONE = "none"

PROJECT_DIR_NAME = ".my-harness"
SCHEMA_TARGET = "schema.yaml"

TEMPLATES_HEADER = re.compile(r"^(?P<indent>[ \t]*)templates:[ \t]*$")
TEMPLATE_ENTRY = re.compile(
    r"^(?P<indent>[ \t]*)(?P<key>prd|dev|spec|test):[ \t]*(?P<value>.*?)[ \t]*$"
)
NULL_TOKENS = frozenset({"", "null", "~"})
WARNING_PATH_UNRESOLVED = "template_path_unresolved: "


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
        kind: 模板类别（``prd`` / ``dev`` / ``spec``）。

    Returns:
        候选元信息列表（按模板文件名排序，含绝对路径 ``path``）。

    Raises:
        Blocked: 模板 frontmatter 非法。
        OSError: 模板文件不可读。
    """
    import init  # 延迟导入：与 init 共用同一份模板扫描口径

    return init._template_candidates(Path(package))[kind]


def _reserved_result(kind: str) -> dict[str, Any]:
    """构造已预留类别的空结果（test 类别当前无模板）。

    Args:
        kind: 模板类别。

    Returns:
        含 ``reserved=True`` 的空结果。
    """
    return {
        "kind": kind,
        "effective": None,
        "source": SOURCE_NONE,
        "effectivePath": None,
        "candidates": [],
        "unique": False,
        "warnings": [],
        "reserved": True,
    }


def _effective_path(
    effective: str | None, candidates: list[dict[str, str]]
) -> str | None:
    """按 ``名称@版本`` 从候选里反查模板绝对路径。

    Args:
        effective: 已定出的有效模板值。
        candidates: 候选元信息列表。

    Returns:
        命中候选的绝对路径；未定出有效值或无匹配候选时为 None。
    """
    if not effective:
        return None
    for candidate in candidates:
        if candidate["name"] + "@" + candidate["version"] == effective:
            return str(candidate["path"])
    return None


def query(kind: str, workspace: Path, package: Path) -> dict[str, Any]:
    """按 project > global 优先级解析模板查询结果。

    Args:
        kind: 模板类别，取 ``prd`` / ``dev`` / ``spec`` / ``test``。
        workspace: 项目工作区根目录。
        package: 发布包根目录（提供模板库）。

    Returns:
        ``{kind, effective, source, effectivePath, candidates, unique, warnings}``；
        test 类别附 ``reserved=True`` 且候选为空；无法反查路径时
        ``effectivePath`` 为 ``None`` 并在 ``warnings`` 说明。

    Raises:
        Blocked: 类别未知或项目级模板声明非法。
    """
    if kind not in TEMPLATE_KINDS:
        raise Blocked("unknown_template_kind: " + str(kind))
    if kind not in SELECTABLE_KINDS:
        return _reserved_result(kind)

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
    effective_path = _effective_path(effective, candidates)
    warnings: list[str] = []
    if effective is not None and effective_path is None:
        warnings.append(WARNING_PATH_UNRESOLVED + kind + ":" + effective)
    return {
        "kind": kind,
        "effective": effective,
        "source": source,
        "effectivePath": effective_path,
        "candidates": candidates,
        "unique": unique,
        "warnings": warnings,
    }
