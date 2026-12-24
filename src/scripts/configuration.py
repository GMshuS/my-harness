"""读取并合并项目级配置，校验格式，解析来源路径并注入业务参数缺省值。

调用：由 ``harness.py`` 的 ``config resolve`` / ``config link`` 调用；init 与
      doctor 复用同一实现。
输入：``<工作区>/.my-harness/`` 下的 schema.yaml、config.yaml、config.local.yaml，
      以及发布包的 ``config/schema.json``（JSON Schema，按 ``$defs`` 逐文件校验）。
输出：``resolve(workspace)`` 返回
      ``{config, effectiveParams, fieldSources, configDigest}``；
      ``link(workspace, ...)`` 返回
      ``{written, path, sources, dryRun}``。

规则：
    1. config.yaml 缺失即 ``Blocked('missing_config')``；schema.yaml 与
       config.local.yaml 允许缺省（缺省时分别取业务参数缺省值 / 无个人覆盖）。
    2. 三个 YAML 文件均用 ``UniqueLoader`` 解析，同一层重复键直接阻断。
    3. config.local.yaml 只能按 id 覆盖已声明来源的 ``localPath``；
       未知 id、越权字段、变更 version 一律阻断。
    4. 相对路径以声明它的配置文件所在目录解析（``localPath`` 输出为绝对路径）。
    5. ``schema.yaml.params`` 覆盖 ``DEFAULT_PARAMS``，得到 3 个业务参数的最终值；
       存量 ``BATCH_MIN_LOC`` 仅为兼容读取，不参与计算也不进入有效参数。

副作用：``resolve`` / ``doctor`` 只读；``link`` 只写 ``config.local.yaml``，不联网、
      不 clone 仓库；来源可达性由 doctor 负责。
依赖：PyYAML 与 jsonschema 均由基地 .venv 提供，仅在使用时延迟导入。
"""

from __future__ import annotations

import copy
import json
import os
import re
import sys
import tomllib
from pathlib import Path
from typing import TYPE_CHECKING, Any

from common import Blocked, is_link, save, sha

if TYPE_CHECKING:
    import yaml

# PyYAML 与 jsonschema 顶层不导入：系统 Python 无第三方依赖时仍可加载本模块，
# 真正解析配置或校验 schema 时才在函数内导入（见 _unique_loader / load_yaml /
# validate / _agent_parsable）。installation 同样下沉到 doctor 相关函数，
# 避免经它间接引入依赖 PyYAML 的 assemble。

PROJECT_DIR_NAME = ".my-harness"
CONFIG_NAME = "config.yaml"
LOCAL_NAME = "config.local.yaml"
DECLARATION_NAME = "schema.yaml"

SCHEMA_DOCUMENT_PATH = Path(__file__).resolve().parent.parent / "config" / "schema.json"
SCHEMA_DEFINITIONS: dict[str, str] = {
    DECLARATION_NAME: "schemaFile",
    CONFIG_NAME: "configFile",
    LOCAL_NAME: "configLocalFile",
}

# 业务参数缺省值：与 plan.md 的批次打包口径一致，agent 运行时经 config resolve 读取。
DEFAULT_PARAMS: dict[str, int] = {
    "BATCH_MAX_LOC": 1500,
    "BATCH_MAX_FILES": 20,
    "BATCH_MAX_HOURS": 20,
}

# 仅为兼容存量 schema.yaml 保留的字段；读取后忽略，不进入 effectiveParams。
IGNORED_PARAMS = frozenset({"BATCH_MIN_LOC"})

SOURCE_KEYS = ("knowledgeSources",)
PATH_FIELDS = ("localPath",)

# config link 的逐条状态：写入 / 存量保留 / 跳过（无输入或路径不可用）。
LINK_STATUS_WRITTEN = "written"
LINK_STATUS_KEPT = "kept"
LINK_STATUS_SKIPPED = "skipped"
# 个人文件里存在、但 config.yaml 未声明的条目：原样保留并在摘要中明示。
REASON_UNDECLARED_ID = "undeclared_id"
LINK_HEADER = "# 个人本机路径：由 my-harness config link 写入（不入库）。\n"


def _unique_mapping(
    loader: yaml.SafeLoader, node: yaml.MappingNode, deep: bool = False
) -> dict:
    """构造映射节点，同一层出现重复键即阻断。

    Args:
        loader: PyYAML 的构造上下文。
        node: 当前映射节点。
        deep: 是否深度构造子节点。

    Returns:
        解析后的字典。

    Raises:
        Blocked: 同一映射内出现重复键。
    """
    result: dict = {}
    for key_node, value_node in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in result:
            raise Blocked("duplicate_yaml_key: " + str(key))
        result[key] = loader.construct_object(value_node, deep=deep)
    return result


_unique_loader_class: type | None = None


def _unique_loader() -> type:
    """惰性创建并缓存拒绝重复键的 YAML 加载器类。

    ``yaml.SafeLoader`` 只能在第三方依赖可用时引用，因此不在模块顶层定义子类。

    Returns:
        已注册重复键构造器的 SafeLoader 子类。
    """
    global _unique_loader_class
    if _unique_loader_class is None:
        import yaml

        class UniqueLoader(yaml.SafeLoader):
            """拒绝重复键的 YAML 解析器，避免个人覆盖或手改造成静默丢字段。"""

        UniqueLoader.add_constructor(
            yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _unique_mapping
        )
        _unique_loader_class = UniqueLoader
    return _unique_loader_class


def project_dir(workspace: Path | str) -> Path:
    """返回工作区下的项目配置目录。

    Args:
        workspace: 项目工作区路径。

    Returns:
        ``<工作区>/.my-harness`` 的绝对路径（不校验存在性）。
    """
    return Path(workspace).resolve() / PROJECT_DIR_NAME


def load_yaml(path: Path | str) -> dict[str, Any]:
    """以延迟创建的 ``UniqueLoader`` 读取并解析 YAML 文件。

    Args:
        path: YAML 文件路径。

    Returns:
        解析后的字典；空文件或非映射内容返回空字典。

    Raises:
        Blocked: YAML 语法错误或出现重复键。
        OSError: 文件不存在或不可读。
    """
    import yaml  # 延迟导入：仅在真正解析配置时需要

    text = Path(path).read_text(encoding="utf-8-sig")
    try:
        value = yaml.load(text, Loader=_unique_loader())
    except Blocked:
        raise
    except yaml.YAMLError as error:
        raise Blocked("invalid_yaml: " + str(path) + ": " + str(error)) from error
    return value if isinstance(value, dict) else {}


def load_schema_document(path: Path | str | None = None) -> dict[str, Any]:
    """读取 JSON Schema 文档并确认含 ``$defs`` 片段。

    Args:
        path: JSON Schema 文件路径；为空时取发布包 ``config/schema.json``。

    Returns:
        解析后的 JSON Schema 文档。

    Raises:
        Blocked: JSON 无法解析或缺少 ``$defs``。
        OSError: 文件不存在或不可读。
    """
    target = Path(path) if path is not None else SCHEMA_DOCUMENT_PATH
    try:
        document = json.loads(target.read_text(encoding="utf-8-sig"))
    except json.JSONDecodeError as error:
        raise Blocked(
            "invalid_config_schema: " + str(target) + ": " + str(error)
        ) from error
    if not isinstance(document, dict) or "$defs" not in document:
        raise Blocked("invalid_config_schema: missing_defs: " + str(target))
    return document


def validate(name: str, value: dict[str, Any], document: dict[str, Any]) -> None:
    """按 schema.json 中登记的片段校验单个配置文件。

    Args:
        name: 配置文件名，必须是 ``SCHEMA_DEFINITIONS`` 的键。
        value: 已解析的配置内容。
        document: 已加载的 JSON Schema 文档。

    Raises:
        Blocked: 文件名未登记，或内容不符合对应片段。
    """
    import jsonschema  # 延迟导入：仅在真正校验配置时需要

    definition = SCHEMA_DEFINITIONS.get(name)
    if definition is None:
        raise Blocked("unknown_config_file: " + name)
    fragment = {
        "$schema": document.get(
            "$schema", "https://json-schema.org/draft/2020-12/schema"
        ),
        "$defs": document["$defs"],
        "$ref": "#/$defs/" + definition,
    }
    try:
        jsonschema.validate(value, fragment, cls=jsonschema.Draft202012Validator)
    except jsonschema.ValidationError as error:
        location = "/".join(str(part) for part in error.absolute_path) or "<root>"
        raise Blocked(
            "invalid_config: " + name + ":" + location + " " + error.message
        ) from error


def merge(base: Any, local: Any) -> Any:
    """把个人覆盖合并进共享配置：带 id 的列表按 id 合并，其余按键递归覆盖。

    Args:
        base: 共享配置（config.yaml）的节点值。
        local: 个人覆盖（config.local.yaml）的节点值。

    Returns:
        合并后的新对象；入参不被修改。

    Notes:
        个人文件里写空列表表示「本项目没有该来源」，此时保留共享值，
        避免个人文件误清空团队共享来源。
    """
    if isinstance(local, dict):
        result = copy.deepcopy(base) if isinstance(base, dict) else {}
        for key, value in local.items():
            if key in SOURCE_KEYS and value == []:
                result[key] = copy.deepcopy(result.get(key, []))
            else:
                result[key] = merge(result.get(key), value)
        return result
    if isinstance(local, list) and local and all(
        isinstance(item, dict) and "id" in item for item in local
    ):
        result = copy.deepcopy(base or [])
        for item in local:
            found = next(
                (
                    index
                    for index, old in enumerate(result)
                    if old.get("id") == item["id"]
                ),
                None,
            )
            if found is None:
                result.append(copy.deepcopy(item))
            else:
                result[found] = merge(result[found], item)
        return result
    return copy.deepcopy(local)


def effective_params(declaration: dict[str, Any] | None = None) -> dict[str, int]:
    """在缺省业务参数之上应用 ``schema.yaml.params``，忽略废弃兼容字段。

    Args:
        declaration: 已校验的 schema.yaml 内容；为空时只用缺省值。

    Returns:
        3 个业务参数的最终值。

    Raises:
        Blocked: 声明里出现未登记且非兼容忽略的参数键（由校验阶段拦截，此处兜底）。
    """
    declared_params = (declaration or {}).get("params", {})
    unknown = set(declared_params) - set(DEFAULT_PARAMS) - IGNORED_PARAMS
    if unknown:
        raise Blocked("unknown_param: " + ",".join(sorted(unknown)))

    params = dict(DEFAULT_PARAMS)
    params.update(
        {
            key: value
            for key, value in declared_params.items()
            if key not in IGNORED_PARAMS
        }
    )
    return params


def load_declaration(
    workspace: Path | str, schema_document: Path | str | None = None
) -> dict[str, Any]:
    """读取并校验 schema.yaml，供 init 与 doctor 复用。

    Args:
        workspace: 项目工作区路径。
        schema_document: JSON Schema 文件路径；为空时取发布包 ``config/schema.json``。

    Returns:
        已校验的 schema.yaml 内容；文件缺失时返回空字典（业务参数走缺省值）。

    Raises:
        Blocked: 内容不符合 schema.json 的 ``schemaFile`` 片段。
        OSError: 文件存在但不可读。
    """
    document = load_schema_document(schema_document)
    return _read_declaration(project_dir(workspace) / DECLARATION_NAME, document, {})


def resolve(
    workspace: Path | str, schema_document: Path | str | None = None
) -> dict[str, Any]:
    """合并项目配置并返回有效配置、业务参数、字段来源与摘要。

    Args:
        workspace: 项目工作区路径。
        schema_document: JSON Schema 文件路径；为空时取发布包 ``config/schema.json``。

    Returns:
        ``{"config": 合并结果, "effectiveParams": 业务参数,
        "fieldSources": 字段来源, "configDigest": 合并结果摘要}``。

    Raises:
        Blocked: 配置文件缺失、格式非法、重复键、重复 id、越权覆盖。
        OSError: 配置文件不可读。
    """
    document = load_schema_document(schema_document)
    root = project_dir(workspace)
    origins: dict[str, str] = {}
    config_file = root / CONFIG_NAME
    if not config_file.is_file():
        raise Blocked("missing_config: " + str(config_file))
    merged = _read_sources(config_file, CONFIG_NAME, document, origins)
    local_file = root / LOCAL_NAME
    if local_file.is_file():
        local = _read_sources(local_file, LOCAL_NAME, document, origins)
        _check_local_scope(local, merged, LOCAL_NAME)
        merged = merge(merged, local)
    declaration = _read_declaration(root / DECLARATION_NAME, document, origins)
    payload = json.dumps(merged, ensure_ascii=False, sort_keys=True)
    return {
        "config": merged,
        "effectiveParams": effective_params(declaration),
        "fieldSources": origins,
        "configDigest": sha(payload.encode("utf-8")),
    }


def source_issues(config: dict[str, Any]) -> list[str]:
    """列出来源路径与入口文件的问题（供 doctor 只读检查）。

    三态判定：无 ``localPath`` → ``missing_local_path``；目录不可达 →
    ``missing_source_path``；``entry`` 文件不存在 → ``missing_entry``。

    Args:
        config: resolve 得到的有效配置（路径已解析为绝对路径）。

    Returns:
        ``["<代码>: <列表>.<id>", ...]``；空列表表示来源路径与入口齐备。
    """
    issues: list[str] = []
    for key in SOURCE_KEYS:
        for source in config.get(key) or []:
            identifier = key + "." + str(source.get("id"))
            local_path = source.get("localPath")
            if not local_path:
                issues.append(ISSUE_MISSING_LOCAL_PATH + ": " + identifier)
                continue
            root = Path(str(local_path))
            if not root.is_dir():
                issues.append(ISSUE_MISSING_SOURCE + ": " + identifier)
                continue
            entry = source.get("entry")
            if entry and not (root / str(entry)).is_file():
                issues.append(ISSUE_MISSING_ENTRY + ": " + identifier)
    return issues


def knowledge_version_issues(
    declared: dict[str, Any], merged: dict[str, Any]
) -> list[str]:
    """比对 config.yaml 与合并结果中的知识库版本号。

    Args:
        declared: config.yaml 原文（未经个人覆盖）。
        merged: resolve 得到的有效配置。

    Returns:
        ``["kb_version_mismatch: <id>", ...]``；版本一致（含未声明）时为空列表。
    """
    before = {
        str(item.get("id")): item.get("version")
        for item in declared.get("knowledgeSources") or []
    }
    after = {
        str(item.get("id")): item.get("version")
        for item in merged.get("knowledgeSources") or []
    }
    return [
        "kb_version_mismatch: " + identifier
        for identifier, version in before.items()
        if after.get(identifier) != version
    ]


def link(
    workspace: Path | str,
    *,
    force: bool = False,
    dry_run: bool = False,
    interactive: bool | None = None,
) -> dict[str, Any]:
    """把知识来源的本机路径写入 ``config.local.yaml``（不入库）。

    规则（见 plan §功能C）：
        1. 读 ``config.yaml`` 的 ``knowledgeSources[]`` 并校验形状；
        2. ``--force`` 时按 ``config.yaml`` 已声明的 ``localPath`` 补齐，不询问；
        3. TTY 且未 ``--force`` 时逐条询问（空输入=跳过）；
        4. 非 TTY 且未 ``--force`` 时全部记 ``skipped``，不写文件；
        5. 只写「目录存在 + ``entry`` 文件存在」的路径，且只允许覆盖已声明 id；
        6. 个人文件里 ``config.yaml`` 未声明的存量条目原样保留（摘要记 ``kept``），
           不静默删除用户的个人配置。

    Args:
        workspace: 项目工作区路径（提供 ``.my-harness/`` 配置）。
        force: 按 ``config.yaml`` 声明的 ``localPath`` 补齐，不进入询问。
        dry_run: 只计算写入计划，不落盘。
        interactive: 是否进入询问；为 None 时按 TTY 与渲染模式自动判定。

    Returns:
        ``{written, path, sources: [{id, localPath, status}], dryRun}``；
        ``status`` 取 ``written`` / ``kept`` / ``skipped``，跳过项附 ``reason``；
        个人文件里 ``config.yaml`` 未声明的存量条目以 ``kept`` + ``undeclared_id``
        原样保留并同列在 ``sources`` 中。

    Raises:
        Blocked: 缺 config.yaml、配置形状非法、出现重复 id。
        OSError: 读取或写入文件失败。
    """
    document = load_schema_document()
    root = project_dir(workspace)
    config_file = root / CONFIG_NAME
    if not config_file.is_file():
        raise Blocked("missing_config: " + str(config_file))
    declared = load_yaml(config_file)
    validate(CONFIG_NAME, declared, document)
    _check_duplicate_ids(declared, CONFIG_NAME)
    _resolve_paths(declared, config_file, {})
    local_file = root / LOCAL_NAME
    existing = _existing_local_paths(local_file, document)
    if interactive is None:
        interactive = _stdin_interactive()
    sources = list(declared.get("knowledgeSources") or [])
    if force or interactive:
        entries = [
            _link_entry(source, existing, force=force, interactive=interactive)
            for source in sources
        ]
    else:
        entries = [_skipped_entry(source, existing) for source in sources]
    # 个人文件里 config.yaml 未声明的条目原样保留（不静默裁掉用户的本机配置），
    # 并在摘要中以 kept + undeclared_id 明示。
    entries.extend(_undeclared_entries(sources, existing))
    payload = _local_document(declared, entries)
    written = False
    if not dry_run and any(item["status"] == LINK_STATUS_WRITTEN for item in entries):
        validate(LOCAL_NAME, payload, document)
        save(local_file, _render_local(payload))
        written = True
    return {
        "written": written,
        "path": str(local_file),
        "sources": entries,
        "dryRun": dry_run,
    }


def _existing_local_paths(
    local_file: Path, document: dict[str, Any]
) -> dict[str, str]:
    """读取已写入的 ``config.local.yaml``，按 id 取本机绝对路径。

    Args:
        local_file: ``config.local.yaml`` 路径。
        document: 已加载的 JSON Schema 文档。

    Returns:
        ``{id: localPath 绝对路径}``；文件缺失或条目缺路径时不含该键。

    Raises:
        Blocked: 文件内容不符合 ``configLocalFile`` 片段。
        OSError: 文件存在但不可读。
    """
    if not local_file.is_file():
        return {}
    value = load_yaml(local_file)
    validate(LOCAL_NAME, value, document)
    _resolve_paths(value, local_file, {})
    return {
        str(item.get("id")): str(item["localPath"])
        for item in value.get("knowledgeSources") or []
        if item.get("localPath")
    }


def _stdin_interactive() -> bool:
    """按当前终端与渲染模式判断是否可进入询问。

    Returns:
        输出为 human 且 stdin 为终端时返回 True。
    """
    import tty_guide  # 延迟导入：与本模块同为纯标准库依赖，避免顶层耦合

    return tty_guide.can_guide(
        mode="auto", env=os.environ, stdin=sys.stdin, stdout=sys.stdout
    )


def _skipped_entry(
    source: dict[str, Any], existing: dict[str, str]
) -> dict[str, Any]:
    """构造「本轮不询问、不写入」的条目（保留存量路径信息）。

    Args:
        source: ``config.yaml`` 中的一条知识来源。
        existing: 已写入的本机路径（按 id）。

    Returns:
        ``{id, localPath, status, reason?}``；无存量路径时附 ``reason``。
    """
    identifier = str(source.get("id"))
    saved = existing.get(identifier)
    entry: dict[str, Any] = {
        "id": identifier,
        "localPath": saved,
        "status": LINK_STATUS_SKIPPED,
    }
    if saved is None:
        entry["reason"] = ISSUE_MISSING_LOCAL_PATH
    return entry


def _link_entry(
    source: dict[str, Any],
    existing: dict[str, str],
    *,
    force: bool,
    interactive: bool,
) -> dict[str, Any]:
    """为一条知识来源决定本机路径与写入状态。

    Args:
        source: ``config.yaml`` 中的一条知识来源。
        existing: 已写入的本机路径（按 id）。
        force: 是否按 ``config.yaml`` 声明的 ``localPath`` 补齐。
        interactive: 是否允许询问用户。

    Returns:
        ``{id, localPath, status, reason?}``；路径不可用时保留存量并记 ``skipped``。
    """
    identifier = str(source.get("id"))
    saved = existing.get(identifier)
    requested = _requested_path(source, force=force, interactive=interactive)
    if requested is None:
        if saved is not None:
            return {
                "id": identifier,
                "localPath": saved,
                "status": LINK_STATUS_KEPT,
            }
        return _skipped_entry(source, existing)
    reason = _path_reason(source, requested)
    if reason is not None:
        entry: dict[str, Any] = {
            "id": identifier,
            "localPath": saved,
            "status": LINK_STATUS_SKIPPED,
            "reason": reason,
        }
        return entry
    status = (
        LINK_STATUS_KEPT
        if saved is not None and Path(saved) == Path(requested)
        else LINK_STATUS_WRITTEN
    )
    return {"id": identifier, "localPath": requested, "status": status}


def _requested_path(
    source: dict[str, Any], *, force: bool, interactive: bool
) -> str | None:
    """按 ``--force`` 或询问结果取本条来源的候选本机路径。

    Args:
        source: ``config.yaml`` 中的一条知识来源。
        force: 是否按声明值补齐（不询问）。
        interactive: 是否允许询问用户。

    Returns:
        绝对路径文本；无可用输入时返回 None。
    """
    if force:
        declared = source.get("localPath")
        return str(declared) if declared else None
    if not interactive:
        return None
    prompt = "知识库「" + str(source.get("id")) + "」本机路径（回车跳过）："
    answer = input(prompt).strip()
    if not answer:
        return None
    return str(Path(answer).expanduser().resolve())


def _path_reason(source: dict[str, Any], local_path: str) -> str | None:
    """校验候选路径的目录与入口文件，返回问题代码。

    Args:
        source: ``config.yaml`` 中的一条知识来源。
        local_path: 候选本机路径（绝对路径）。

    Returns:
        ``missing_source_path`` / ``missing_entry``；可用时返回 None。
    """
    root = Path(local_path)
    if not root.is_dir():
        return ISSUE_MISSING_SOURCE
    entry = source.get("entry")
    if entry and not (root / str(entry)).is_file():
        return ISSUE_MISSING_ENTRY
    return None


def _undeclared_entries(
    sources: list[dict[str, Any]], existing: dict[str, str]
) -> list[dict[str, Any]]:
    """列出个人文件里存在、但 ``config.yaml`` 未声明的条目。

    这些条目属于用户个人配置（不入库），重写文件时必须原样保留，
    否则 ``_render_local`` 的整份覆盖会静默删掉它们。

    Args:
        sources: ``config.yaml`` 中的知识来源列表（提供已声明 id）。
        existing: 已写入的本机路径（按 id）。

    Returns:
        ``[{id, localPath, status, reason}]``；无未声明条目时为空列表。
    """
    declared = {str(source.get("id")) for source in sources}
    return [
        {
            "id": identifier,
            "localPath": path,
            "status": LINK_STATUS_KEPT,
            "reason": REASON_UNDECLARED_ID,
        }
        for identifier, path in existing.items()
        if identifier not in declared
    ]


def _local_document(
    declared: dict[str, Any], entries: list[dict[str, Any]]
) -> dict[str, Any]:
    """按条目结果组装 ``config.local.yaml`` 内容（只保留有路径的条目）。

    Args:
        declared: ``config.yaml`` 内容（提供 version）。
        entries: 逐条链接结果；含未声明但需保留的存量条目。

    Returns:
        待写入的 ``configLocalFile`` 形状字典。
    """
    payload: dict[str, Any] = {}
    if declared.get("version") is not None:
        payload["version"] = declared["version"]
    payload["knowledgeSources"] = [
        {"id": item["id"], "localPath": item["localPath"]}
        for item in entries
        if item.get("localPath")
    ]
    return payload


def _render_local(payload: dict[str, Any]) -> str:
    """把个人配置渲染为带说明头的 YAML 文本。

    Args:
        payload: 已校验的 ``configLocalFile`` 内容。

    Returns:
        UTF-8 YAML 文本（含一行注释头）。
    """
    import yaml  # 延迟导入：仅在真正写文件时需要

    body = yaml.safe_dump(
        payload, allow_unicode=True, sort_keys=False, default_flow_style=False
    )
    return LINK_HEADER + body


def _read_sources(
    file: Path,
    name: str,
    document: dict[str, Any],
    origins: dict[str, str],
) -> dict[str, Any]:
    """读取单个来源配置文件：解析、校验、查重、记来源、解析路径。

    Args:
        file: 配置文件路径。
        name: 配置文件名（用于校验片段与来源标注）。
        document: 已加载的 JSON Schema 文档。
        origins: 字段来源记录，原地更新。

    Returns:
        解析后的配置内容（路径已解析为绝对路径）。

    Raises:
        Blocked: 内容非法、重复 id 或重复键。
        OSError: 文件不可读。
    """
    value = load_yaml(file)
    validate(name, value, document)
    _check_duplicate_ids(value, name)
    _record_origins(value, str(file), "", origins)
    _resolve_paths(value, file, origins)
    return value


def _read_declaration(
    file: Path, document: dict[str, Any], origins: dict[str, str]
) -> dict[str, Any]:
    """读取 schema.yaml：可选文件，缺失返回空字典。

    Args:
        file: schema.yaml 路径。
        document: 已加载的 JSON Schema 文档。
        origins: 字段来源记录，原地更新。

    Returns:
        已校验的声明内容。

    Raises:
        Blocked: 内容不符合 ``schemaFile`` 片段。
        OSError: 文件存在但不可读。
    """
    if not file.is_file():
        return {}
    declaration = load_yaml(file)
    validate(DECLARATION_NAME, declaration, document)
    _record_origins(declaration, str(file), "", origins)
    return declaration


def _check_duplicate_ids(value: dict[str, Any], name: str) -> None:
    """检查来源列表内的 id 唯一性。

    Args:
        value: 配置文件内容。
        name: 配置文件名（用于错误定位）。

    Raises:
        Blocked: 同一来源列表出现重复 id。
    """
    for key in SOURCE_KEYS:
        seen: set[str] = set()
        for source in value.get(key, []):
            identifier = source["id"]
            if identifier in seen:
                raise Blocked("duplicate_id: " + name + ":" + key + "." + identifier)
            seen.add(identifier)


def _check_local_scope(
    local: dict[str, Any], merged: dict[str, Any], name: str
) -> None:
    """确认个人覆盖只作用于已声明来源，且不篡改版本等强制项。

    Args:
        local: config.local.yaml 内容。
        merged: 已合并的共享配置（此时等于 config.yaml 内容）。
        name: 配置文件名（用于错误定位）。

    Raises:
        Blocked: 覆盖 version，或覆盖未在 config.yaml 声明的来源 id。
    """
    if "version" in local and merged.get("version") != local["version"]:
        raise Blocked("version_override: " + name)
    for key in SOURCE_KEYS:
        known = {source["id"] for source in merged.get(key, [])}
        for source in local.get(key, []):
            if source["id"] not in known:
                raise Blocked(
                    "unknown_source_id: " + name + ":" + key + "." + source["id"]
                )


def _record_origins(
    node: Any, source: str, prefix: str, origins: dict[str, str]
) -> None:
    """记录每个字段的来源文件（点号路径 → 文件绝对路径）。

    Args:
        node: 当前节点值。
        source: 声明该字段的文件路径。
        prefix: 当前节点的点号路径前缀。
        origins: 字段来源记录，原地更新。
    """
    if isinstance(node, dict):
        for key, child in node.items():
            child_prefix = prefix + "." + str(key) if prefix else str(key)
            _record_origins(child, source, child_prefix, origins)
        return
    if isinstance(node, list):
        origins[prefix] = source
        for index, child in enumerate(node):
            label = (
                child.get("id", str(index)) if isinstance(child, dict) else str(index)
            )
            _record_origins(child, source, prefix + "." + str(label), origins)
        return
    origins[prefix] = source


def _resolve_paths(
    value: dict[str, Any], file: Path, origins: dict[str, str]
) -> None:
    """把来源的路径字段按声明它的文件所在目录解析为绝对路径。

    Args:
        value: 配置文件内容，原地更新。
        file: 声明这些字段的配置文件路径。
        origins: 字段来源记录，原地更新。
    """
    for key in SOURCE_KEYS:
        for source in value.get(key, []):
            for field in PATH_FIELDS:
                if field in source:
                    source[field] = str((file.parent / source[field]).resolve())
                    origins[key + "." + source["id"] + "." + field] = str(file)


# doctor 检查项代码：与 plan §功能A / §功能C 数据模型一致，issues[] 以这些代码为前缀。
ISSUE_MISSING_MANIFEST = "missing_installation_manifest"
ISSUE_HASH_MISMATCH = "manifest_hash_mismatch"
ISSUE_UNPARSABLE_AGENT = "unparsable_agent_file"
ISSUE_UNPARSABLE_SKILL = "unparsable_skill_file"
ISSUE_SKILL_LINK_BROKEN = "skill_link_broken"
ISSUE_MISSING_SOURCE = "missing_source_path"
ISSUE_MISSING_LOCAL_PATH = "missing_local_path"
ISSUE_MISSING_ENTRY = "missing_entry"
ISSUE_KB_VERSION = "kb_version_mismatch"
ISSUE_MISSING_VENV = "missing_venv"

# 非阻断告警代码：进 warnings[]，不参与 doctor 的阻断判定。
WARNING_NESTED_AGENT = "nested_agent_path"

# 成品文件反向解析：md 检查 frontmatter 为映射，toml 走标准库 tomllib。
MD_FRONTMATTER = re.compile(
    r"\A---[ \t]*\r?\n(?P<body>.*?)\r?\n---(?:[ \t]*\r?\n|\Z)", re.DOTALL
)


def _nested_agent_warnings(base: Path, manifest: dict[str, Any]) -> list[str]:
    """列出嵌套在发现目录子目录下的成品路径（非阻断告警）。

    OpenCode V2 由文件路径推导 agent ID：成品直接放在发现目录下才是单段 ID，
    落在子目录会被当成 ``目录/名称`` 形式的多段 ID。这里只报告不阻断。

    Args:
        base: 用户级基地目录（用于定位工具发现目录的用户根）。
        manifest: 归属清单（读取 ``assembly`` 段）。

    Returns:
        ``["nested_agent_path: <路径>", ...]``；无法读取某工具 manifest 时跳过该工具。
    """
    assembly = manifest.get("assembly") or {}
    if not assembly:
        return []
    try:
        import adapters  # 延迟导入：manifest 解析依赖 PyYAML
        import installation  # 延迟导入：工具发现目录的用户根与安装口径一致
    except ImportError:
        return []
    tool_root = installation.tool_home()
    warnings: list[str] = []
    for tool, agents in assembly.items():
        try:
            tool_manifest = adapters.read_manifest(adapters.manifest_path(str(tool)))
            directory = adapters.discovery_dir(tool_manifest, "user", tool_root)
        except (Blocked, OSError, ValueError):
            continue
        for info in (agents or {}).values():
            path = Path(str(info.get("path")))
            if not path.is_absolute():
                path = base / path
            try:
                relative = path.resolve().relative_to(directory.resolve())
            except (OSError, ValueError):
                continue
            if len(relative.parts) > 1:
                warnings.append(
                    WARNING_NESTED_AGENT + ": " + _display_path(path, tool_root)
                )
    return warnings


def _display_path(path: Path, home: Path) -> str:
    """把路径渲染成用户可读形式（位于用户根下时以 ``~/`` 开头）。

    Args:
        path: 待渲染的路径。
        home: 工具发现目录的用户根。

    Returns:
        相对用户根的 ``~/...`` 文本；根外路径原样返回。
    """
    try:
        return "~/" + path.resolve().relative_to(home.resolve()).as_posix()
    except (OSError, ValueError):
        return str(path)


def doctor(
    workspace: Path | str,
    base: Path | str | None = None,
    schema_document: Path | str | None = None,
) -> dict[str, Any]:
    """只读检查安装完整性与配置一致性，汇总问题清单（不写任何文件）。

    检查项（见 plan §功能A / §功能C）：
        1. 基地 ``.venv/`` 存在（``missing_venv``）；
        2. 归属清单登记的成品哈希一致（``manifest_hash_mismatch``，口径复用
           installation.hash_issues）；
        3. 发现目录成品文件可被反向解析（``unparsable_agent_file``）；
        4. 配置的来源路径可达（``missing_source_path``）与入口文件存在
           （``missing_entry``），未声明 ``localPath`` 记 ``missing_local_path``；
        5. 知识库版本与 config.local 覆盖后一致（``kb_version_mismatch``，复用
           knowledge_version_issues）；
        6. 归属清单缺失（``missing_installation_manifest``）；
        7. skill 目录的 SKILL.md 可被反向解析（``unparsable_skill_file``）。
    ``hostRuntimeVerified`` 恒为 False：不实际驱动工具加载，仅列入报告不阻断。
    成品路径嵌套在发现目录子目录下时记入非阻断的 ``warnings[]``（``nested_agent_path``），
    因为 OpenCode V2 会把子目录路径当作嵌套 agent ID。

    Args:
        workspace: 项目工作区路径（提供 ``.my-harness/`` 配置）。
        base: 用户级基地目录；为空时取 ``installation.base_dir()``（可被环境变量注入）。
        schema_document: JSON Schema 文件路径；为空时取发布包 ``config/schema.json``。

    Returns:
        ``{workspace, base, configDigest, hostRuntimeVerified, issues, warnings}``；
        ``issues`` / ``warnings`` 均为 ``["<代码>: <明细>", ...]``，空列表表示无问题。

    Raises:
        Blocked: 配置本身无法解析（如缺 config.yaml 或重复键），由调用方决定如何呈现。
        OSError: 配置或成品文件不可读（读取异常按不可解析记入 issues，不抛出）。
    """
    import installation  # 延迟导入：基地探测依赖第三方包

    if base is not None:
        resolved_base = Path(base).resolve()
    else:
        resolved_base = installation.base_dir()
    issues: list[str] = []

    manifest = installation.load_manifest(resolved_base)
    if not manifest.get("files") and not manifest.get("assembly"):
        issues.append(ISSUE_MISSING_MANIFEST + ": " + str(resolved_base))
        _check_base_layout(resolved_base, manifest, issues)
        _check_agents(resolved_base, manifest, issues)
        _check_skills(resolved_base, manifest, issues)
        resolved = resolve(workspace, schema_document)
        return _doctor_report(
            workspace,
            resolved_base,
            resolved,
            issues,
            _nested_agent_warnings(resolved_base, manifest),
        )

    _check_base_layout(resolved_base, manifest, issues)
    _check_agents(resolved_base, manifest, issues)
    _check_skills(resolved_base, manifest, issues)

    resolved = resolve(workspace, schema_document)
    issues.extend(source_issues(resolved["config"]))
    declared = _read_declared_config(workspace, schema_document)
    issues.extend(knowledge_version_issues(declared, resolved["config"]))
    return _doctor_report(
        workspace,
        resolved_base,
        resolved,
        issues,
        _nested_agent_warnings(resolved_base, manifest),
    )


def _check_base_layout(
    base: Path, manifest: dict[str, Any], issues: list[str]
) -> None:
    """检查基地运行环境（.venv）与归属成品哈希。

    Args:
        base: 用户级基地目录。
        manifest: 归属清单（可能为空）。
        issues: 问题清单，原地追加。
    """
    import bootstrap  # 延迟导入：纯标准库，口径与运行时定位一致
    import installation  # 延迟导入：基地布局常量来自 installation

    # 基地只存状态：运行依赖由基地 .venv 提供（D13 / F-5）。
    if not bootstrap.venv_dir(base).is_dir():
        issues.append(ISSUE_MISSING_VENV + ": " + str(base))

    for mismatch in installation.hash_issues(base, manifest):
        issues.append(ISSUE_HASH_MISMATCH + ": " + mismatch["label"])


def _check_agents(
    base: Path, manifest: dict[str, Any], issues: list[str]
) -> None:
    """反向解析归属清单登记的每个成品文件，检出结构不自洽的 agent 文件。

    Args:
        base: 用户级基地目录（用于兜底解析相对路径的成品）。
        manifest: 归属清单的 ``assembly`` 段。
        issues: 问题清单，原地追加。
    """
    for tool, agents in (manifest.get("assembly") or {}).items():
        for agent, info in (agents or {}).items():
            path = Path(str(info.get("path")))
            if not path.is_absolute():
                path = base / path
            label = str(tool) + "/" + str(agent)
            if not _agent_parsable(path):
                issues.append(ISSUE_UNPARSABLE_AGENT + ": " + label)


def _agent_parsable(path: Path) -> bool:
    """判断一个成品文件是否可被反向解析（结构自洽，只读）。

    Args:
        path: 成品文件路径。

    Returns:
        md 文件含可解析 frontmatter、或 toml 文件可被 tomllib 加载时为 True；
        文件缺失、编码错误或格式非法时为 False（不抛异常）。
    """
    import yaml  # 延迟导入：仅 md frontmatter 分支需要，toml 分支保持零依赖

    try:
        text = path.read_text(encoding="utf-8")
    except (OSError, UnicodeError):
        return False
    if path.suffix == ".toml":
        try:
            value = tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            return False
        return isinstance(value, dict)
    match = MD_FRONTMATTER.match(text)
    if match is None:
        return False
    try:
        frontmatter = yaml.safe_load(match.group("body"))
    except yaml.YAMLError:
        return False
    return isinstance(frontmatter, dict)


def _check_skills(
    base: Path, manifest: dict[str, Any], issues: list[str]
) -> None:
    """反向解析归属清单登记的每个 skill 的 SKILL.md，检出结构不自洽的目录。

    Args:
        base: 用户级基地目录（用于兜底解析相对路径）。
        manifest: 归属清单。
        issues: 问题清单，原地追加。
    """
    import yaml  # 延迟导入：仅 frontmatter 分支需要

    for tool, skills in (manifest.get("skillsAssembly") or {}).items():
        if tool == "_canonical":
            continue
        for skill, info in (skills or {}).items():
            path = Path(str(info.get("path")))
            if not path.is_absolute():
                path = base / path
            label = str(tool) + "/" + str(skill)
            if info.get("kind") == "link":
                target = info.get("linkTo")
                if (
                    not is_link(path)
                    or (target and str(path.resolve()) != str(Path(target).resolve()))
                ):
                    issues.append(ISSUE_SKILL_LINK_BROKEN + ": " + label)
                    continue
                entry = Path(str(target)) / "SKILL.md"  # 跟随到 canonical 校验正文
            else:
                entry = path / "SKILL.md"
            try:
                text = entry.read_text(encoding="utf-8")
            except (OSError, UnicodeError):
                issues.append(ISSUE_UNPARSABLE_SKILL + ": " + label)
                continue
            match = MD_FRONTMATTER.match(text)
            if match is None:
                issues.append(ISSUE_UNPARSABLE_SKILL + ": " + label)
                continue
            try:
                frontmatter = yaml.safe_load(match.group("body"))
            except yaml.YAMLError:
                issues.append(ISSUE_UNPARSABLE_SKILL + ": " + label)
                continue
            if not isinstance(frontmatter, dict):
                issues.append(ISSUE_UNPARSABLE_SKILL + ": " + label)


def _read_declared_config(
    workspace: Path | str, schema_document: Path | str | None = None
) -> dict[str, Any]:
    """读取未经个人覆盖的 config.yaml 原文，供 KB 版本比对。

    Args:
        workspace: 项目工作区路径。
        schema_document: JSON Schema 文件路径（仅用于触发文档加载校验）。

    Returns:
        config.yaml 原文；文件缺失时返回空字典（差异由 resolve 阶段拦截）。
    """
    load_schema_document(schema_document)
    path = project_dir(workspace) / CONFIG_NAME
    return load_yaml(path) if path.is_file() else {}


def _doctor_report(
    workspace: Path | str,
    base: Path,
    resolved: dict[str, Any],
    issues: list[str],
    warnings: list[str] | None = None,
) -> dict[str, Any]:
    """组装 doctor 报告。

    Args:
        workspace: 项目工作区路径。
        base: 用户级基地目录。
        resolved: ``resolve`` 的四键结果。
        issues: 问题清单。
        warnings: 非阻断告警清单；为空时输出空列表。

    Returns:
        doctor 报告字典（``hostRuntimeVerified`` 恒为 False）。
    """
    return {
        "workspace": str(Path(workspace).resolve()),
        "base": str(base),
        "configDigest": resolved["configDigest"],
        "effectiveParams": resolved["effectiveParams"],
        "hostRuntimeVerified": False,
        "issues": issues,
        "warnings": list(warnings or []),
    }
