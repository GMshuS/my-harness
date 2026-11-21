"""项目初始化：检测基地、建骨架、播种四配置、列模板候选并写入模板选择。

调用：``harness.py`` 的 ``init`` 子命令分派。
输入：``--workspace``（项目根）、``--package``（发布包根，提供 config 样例与模板库）、
      ``--template``（统一模板选择，支持 名称/版本前缀模糊匹配，可重复）、
      兼容字段 ``--template-dev`` / ``--template-prd``（模板名或 ``名称@版本``）、
      ``--force``、``--dry-run``。
输出：初始化摘要（基座、项目目录、配置播种清单、模板候选、最终选择、备份、是否幂等）。

流程（对应 design「init」与 plan 功能 F）：
    1. 检测基地已装：``<基地>/VERSION`` 与 ``<基地>/scripts/harness.py`` 必须存在，否则阻断；
    2. 建骨架目录 ``<工作区>/zmcpz-harness/``；
    3. 从发布包 ``config/*.example.yaml`` 与 ``config/schema.json`` 播种四配置，
       已存在不覆盖，``--force`` 才覆盖并先备份；
    4. 扫 ``templates/<kind>/*.md`` 的 frontmatter 列候选；未显式选定的类别在
       非 dry-run 下以 DecisionRequired（退出码 3）要求人工决定，dry-run 只列候选；
    5. 把模板选择以 ``名称@版本`` 写入 ``schema.yaml.templates``；
    6. 可重入：四配置齐备且模板已定时再次执行返回 ``unchanged=True``，不改动文件。

只读边界：本命令只写项目骨架与一个 init 备份目录；不写业务资料、不拉产品 PRD、
不联网、不修改已存在的需求档案目录。模板元信息用 PyYAML 解析（不经 jsonschema），
依赖由基地 .venv 提供。
"""

from __future__ import annotations

import re
import time
from collections.abc import Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from common import Blocked, DecisionRequired, save, sha

# PyYAML 仅在读取模板 frontmatter 时用到（见 _read_candidate）；
# installation 及其间接依赖也在真正调用的函数内导入，
# 保证系统 Python 无第三方依赖也能加载本模块并解析入口 --help。

# 与 configuration.PROJECT_DIR_NAME 保持一致：此处独立定义，避免导入 configuration
# （其依赖 jsonschema，由基地 .venv 提供），测试守护两处取值相同。
PROJECT_DIR_NAME = "zmcpz-harness"
CONFIG_DIR_NAME = "config"
TEMPLATES_DIR_NAME = "templates"

SCHEMA_SOURCE = "schema.example.yaml"
CONFIG_SOURCE = "config.example.yaml"
LOCAL_SOURCE = "config.local.example.yaml"
SCHEMA_JSON_SOURCE = "schema.json"

SCHEMA_TARGET = "schema.yaml"
CONFIG_TARGET = "config.yaml"
LOCAL_TARGET = "config.local.yaml"
SCHEMA_JSON_TARGET = "schema.json"

TEMPLATE_KINDS = ("prd", "dev", "test")
SELECTABLE_KINDS = ("prd", "dev")
CANDIDATE_FIELDS = ("name", "version", "applicable", "summary", "schema")
TEMPLATE_FRONTMATTER = re.compile(
    r"\A---[ \t]*\r?\n(?P<body>.*?)\r?\n---(?:[ \t]*\r?\n|\Z)", re.DOTALL
)
TEMPLATE_VALUE = re.compile(
    r"(?m)^(?P<indent>[ \t]*)(?P<key>prd|dev|test):[ \t]*null[ \t]*$"
)
TEMPLATE_KIND_PREFIX = re.compile(
    r"^(?P<kind>prd|dev)\s*[:=]\s*(?P<value>.+)$", re.IGNORECASE
)
INIT_BACKUP_PREFIX = "init-"


@dataclass(frozen=True)
class InitRequest:
    """init 的入参。

    Attributes:
        workspace: 项目工作区根目录（骨架建在其下的 ``zmcpz-harness/``）。
        package: 发布包根目录，提供 ``config/`` 样例与 ``templates/`` 模板库。
        template: 统一模板选择（字符串、逗号串或序列）；每项可为 ``名称`` /
            ``名称@版本`` / ``类别:名称`` / ``类别:名称@版本``，类别取 prd / dev。
        template_dev: 兼容字段：开发模板名或 ``名称@版本``；为空表示尚未选定。
        template_prd: 兼容字段：PRD 模板名或 ``名称@版本``；为空表示尚未选定。
        force: 覆盖已存在的配置（覆盖前先备份）。
        dry_run: 只输出计划与候选，不写任何文件。
        templates: ``template`` 的序列别名，便于测试直接传多个统一选择。
    """

    workspace: Path
    package: Path
    template_dev: str | None = None
    template_prd: str | None = None
    force: bool = False
    dry_run: bool = False
    template: str | Sequence[str] | None = None
    templates: tuple[str, ...] = ()


def init(request: InitRequest) -> dict[str, Any]:
    """执行项目初始化：检测基地 → 建骨架 → 播种配置 → 选模板 → 写模板选择。

    Args:
        request: 初始化入参（见 ``InitRequest``）。

    Returns:
        初始化摘要字典，含 ``base`` / ``workspace`` / ``project`` / ``dryRun`` /
        ``unchanged`` / ``backup`` / ``configs`` / ``candidates`` / ``selected``。

    Raises:
        Blocked: 基地未安装、配置样例缺失、模板名未知或有歧义、模板元信息非法。
        DecisionRequired: 非 dry-run 下有类别未选定模板（携带候选清单）。
        OSError: 建目录或写文件失败。
    """
    import installation  # 延迟导入：基地探测依赖第三方包

    workspace = Path(request.workspace).resolve()
    package = Path(request.package).resolve()
    base = installation.base_dir()
    _require_installed(base)

    sources = _config_sources(package)
    candidates = _template_candidates(package)
    project = workspace / PROJECT_DIR_NAME
    config_plan = _config_plan(project, sources, request.force)
    schema_is_fresh = not (project / SCHEMA_TARGET).is_file() or request.force

    selected = _select_templates(candidates, request)
    if schema_is_fresh:
        missing = [kind for kind in SELECTABLE_KINDS if selected.get(kind) is None]
        if missing and not request.dry_run:
            raise DecisionRequired(
                "template_selection_required: " + ",".join(missing),
                data={
                    "kind": "template",
                    "choices": {
                        kind: [
                            item["name"] + "@" + item["version"]
                            for item in candidates.get(kind, [])
                        ]
                        for kind in missing
                    },
                    "prompt": "请选择模板（序号或 名称@版本，多个用逗号分隔）",
                    "multi": False,
                    "candidates": candidates,
                    "missing": missing,
                    "project": str(project),
                },
            )

    summary: dict[str, Any] = {
        "base": str(base),
        "workspace": str(workspace),
        "project": str(project),
        "dryRun": request.dry_run,
        "unchanged": _is_unchanged(config_plan, schema_is_fresh, selected),
        "backup": None,
        "configs": [
            {"name": item["name"], "action": item["action"], "path": item["path"]}
            for item in config_plan
        ],
        "candidates": candidates,
        "selected": selected,
    }
    if request.dry_run or summary["unchanged"]:
        return summary

    backup = _backup_overwritten(base, project, config_plan)
    _write_configs(project, config_plan, selected, schema_is_fresh)
    summary["backup"] = backup
    return summary


def _require_installed(base: Path) -> None:
    """确认基地已安装（VERSION 与实现入口齐全）。

    Args:
        base: 用户级基地目录。

    Raises:
        Blocked: 基地缺少 VERSION 或 ``scripts/harness.py``。
    """
    import installation  # 延迟导入：基地探测依赖第三方包

    if not (base / installation.VERSION_NAME).is_file():
        raise Blocked("installation_required: " + str(base))
    harness = base / installation.SCRIPTS_DIR_NAME / installation.HARNESS_MODULE
    if not harness.is_file():
        raise Blocked("installation_required: " + str(base))


def _config_sources(package: Path) -> dict[str, bytes]:
    """读取发布包内四份配置的样例字节。

    Args:
        package: 发布包根目录。

    Returns:
        ``{目标文件名: 样例字节}``，顺序为 schema.yaml / config.yaml /
        config.local.yaml / schema.json。

    Raises:
        Blocked: 任一配置样例缺失。
        OSError: 样例不可读。
    """
    mapping = (
        (SCHEMA_SOURCE, SCHEMA_TARGET),
        (CONFIG_SOURCE, CONFIG_TARGET),
        (LOCAL_SOURCE, LOCAL_TARGET),
        (SCHEMA_JSON_SOURCE, SCHEMA_JSON_TARGET),
    )
    result: dict[str, bytes] = {}
    for source, target in mapping:
        path = package / CONFIG_DIR_NAME / source
        if not path.is_file():
            raise Blocked("missing_config_template: " + source)
        result[target] = path.read_bytes()
    return result


def _config_plan(
    project: Path, sources: dict[str, bytes], force: bool
) -> list[dict[str, Any]]:
    """计算四配置播种计划（只读比对，不落盘）。

    Args:
        project: 项目骨架目录。
        sources: ``{目标文件名: 样例字节}``。
        force: 是否覆盖已存在的配置。

    Returns:
        ``[{name, path, data, action, sha}]``；
        ``action`` 为 ``create`` / ``overwrite`` / ``keep``。
    """
    plan: list[dict[str, Any]] = []
    for name in (SCHEMA_TARGET, CONFIG_TARGET, LOCAL_TARGET, SCHEMA_JSON_TARGET):
        data = sources[name]
        target = project / name
        if not target.exists():
            action = "create"
        elif force:
            action = "overwrite"
        else:
            action = "keep"
        plan.append(
            {
                "name": name,
                "path": str(target),
                "data": data,
                "action": action,
                "sha": sha(data),
            }
        )
    return plan


def _template_candidates(package: Path) -> dict[str, list[dict[str, str]]]:
    """扫描模板库，列出每个类别的候选元信息。

    Args:
        package: 发布包根目录。

    Returns:
        ``{类别: [{name, version, applicable, summary, schema, path}]}``；
        ``path`` 为模板文件绝对路径，供人核对；无模板的类别返回空列表。

    Raises:
        Blocked: 模板 frontmatter 无法解析或缺必填字段。
        OSError: 模板文件不可读。
    """
    result: dict[str, list[dict[str, str]]] = {}
    for kind in TEMPLATE_KINDS:
        directory = package / TEMPLATES_DIR_NAME / kind
        items: list[dict[str, str]] = []
        if directory.is_dir():
            for path in sorted(directory.glob("*.md")):
                if path.is_symlink():
                    raise Blocked("template_symlink: " + str(path))
                items.append(_read_candidate(path))
        result[kind] = items
    return result


def _read_candidate(path: Path) -> dict[str, str]:
    """解析单个模板的 frontmatter 元信息。

    Args:
        path: 模板 Markdown 文件路径。

    Returns:
        含 ``CANDIDATE_FIELDS`` 五字段与模板绝对路径的字典。

    Raises:
        Blocked: frontmatter 缺失、非法 YAML 或缺必填字段。
        OSError: 文件不可读。
    """
    import yaml  # 延迟导入：仅解析模板 frontmatter 时需要

    text = path.read_text(encoding="utf-8-sig")
    match = TEMPLATE_FRONTMATTER.match(text)
    if match is None:
        raise Blocked("template_missing_frontmatter: " + str(path))
    try:
        meta = yaml.safe_load(match.group("body"))
    except yaml.YAMLError as error:
        raise Blocked("template_invalid_frontmatter: " + str(path)) from error
    if not isinstance(meta, dict):
        raise Blocked("template_invalid_frontmatter: " + str(path))
    missing = [field for field in CANDIDATE_FIELDS if not meta.get(field)]
    if missing:
        raise Blocked("template_missing_field: " + ",".join(missing) + ": " + str(path))
    candidate = {field: str(meta[field]) for field in CANDIDATE_FIELDS}
    candidate["path"] = str(path)
    return candidate


def _select_templates(
    candidates: dict[str, list[dict[str, str]]], request: InitRequest
) -> dict[str, str | None]:
    """把统一模板参数与兼容参数解析为 ``名称@版本``。

    Args:
        candidates: ``_template_candidates`` 的返回结构。
        request: 初始化入参（提供统一与兼容模板选择字段）。

    Returns:
        ``{类别: 名称@版本 或 None}``；``test`` 类别恒为 None（本期无模板）。

    Raises:
        Blocked: 模板名未知、类别非法或同时匹配到多个候选。
    """
    selected: dict[str, str | None] = {}
    for item in _unified_values(request):
        kind, value = _match_unified(item, candidates)
        if kind in selected and selected[kind] != value:
            raise Blocked("ambiguous_template: " + kind + ":" + item)
        selected[kind] = value
    given = {"prd": request.template_prd, "dev": request.template_dev}
    for kind in SELECTABLE_KINDS:
        requested = given[kind]
        if requested is None or not requested.strip():
            continue
        selected[kind] = _match_candidate(kind, requested.strip(), candidates[kind])
    for kind in SELECTABLE_KINDS:
        selected.setdefault(kind, None)
    selected["test"] = None
    return selected


def _unified_values(request: InitRequest) -> list[str]:
    """展平统一模板参数为非空字符串列表。

    Args:
        request: 初始化入参。

    Returns:
        已去空白、按输入顺序排列的选择项；兼容字段不在此处理。
    """
    values: list[str] = []
    sources: tuple[str | Sequence[str] | None, ...] = (
        request.template,
        request.templates,
    )
    for source in sources:
        if source is None:
            continue
        parts = source.split(",") if isinstance(source, str) else list(source)
        values.extend(part.strip() for part in parts if part.strip())
    return values


def _split_kind_prefix(item: str) -> tuple[str | None, str]:
    """拆出 ``类别:模板`` 形式中的类别。

    Args:
        item: 用户输入的单个选择项。

    Returns:
        ``(类别或 None, 模板表达式)``；类别已转为小写。
    """
    match = TEMPLATE_KIND_PREFIX.match(item)
    if match is None:
        return None, item
    return match.group("kind").lower(), match.group("value").strip()


def _match_unified(
    item: str, candidates: dict[str, list[dict[str, str]]]
) -> tuple[str, str]:
    """把统一选择项匹配到唯一类别与 ``名称@版本``。

    匹配规则：大小写不敏感；``类别:`` / ``类别=`` 显式限定范围；
    名称或版本支持前缀匹配。精确名与精确版本优先于前缀命中。

    Args:
        item: 用户输入的单个选择项。
        candidates: ``_template_candidates`` 的返回结构。

    Returns:
        ``(类别, 名称@版本)``。

    Raises:
        Blocked: 类别未知、无匹配候选或多个候选匹配。
    """
    kind_hint, requested = _split_kind_prefix(item)
    kinds = (kind_hint,) if kind_hint is not None else SELECTABLE_KINDS
    ranked: list[tuple[int, str, str]] = []
    best_rank = 0
    for kind in kinds:
        if kind not in SELECTABLE_KINDS:
            raise Blocked("unknown_template_kind: " + str(kind))
        rank, matches = _fuzzy_matches(requested, candidates.get(kind, []))
        if rank == 0:
            continue
        if rank > best_rank:
            best_rank = rank
            ranked = [(rank, kind, value) for value in matches]
        elif rank == best_rank:
            ranked.extend((rank, kind, value) for value in matches)
    if not ranked:
        scope = str(kind_hint) if kind_hint is not None else "prd/dev"
        raise Blocked("unknown_template: " + scope + ":" + requested)
    if len(ranked) > 1:
        scope = str(kind_hint) if kind_hint is not None else "prd/dev"
        raise Blocked("ambiguous_template: " + scope + ":" + requested)
    return ranked[0][1], ranked[0][2]


def _fuzzy_matches(
    requested: str, items: list[dict[str, str]]
) -> tuple[int, list[str]]:
    """计算某类别内与输入最匹配的候选及优先级。

    Args:
        requested: 模板表达式（可含 ``@版本``）。
        items: 该类别的候选列表。

    Returns:
        ``(最高匹配分, 候选 ``名称@版本`` 列表)``；无命中时分为 0。
    """
    name_part, separator, version_part = requested.partition("@")
    if not name_part:
        return 0, []
    target_name = name_part.casefold()
    target_version = version_part.strip().casefold() if separator else ""
    ranked: list[tuple[int, str]] = []
    for item in items:
        rank = _rank_candidate(target_name, target_version, item)
        if rank > 0:
            ranked.append((rank, item["name"] + "@" + item["version"]))
    if not ranked:
        return 0, []
    best = max(rank for rank, _value in ranked)
    values = list(dict.fromkeys(value for rank, value in ranked if rank == best))
    return best, values


def _rank_candidate(
    target_name: str, target_version: str, item: dict[str, str]
) -> int:
    """给单个候选打分，分数越高表示匹配越精确。

    Args:
        target_name: 输入名称（已小写）。
        target_version: 输入版本（已小写，空表示未指定）。
        item: 候选元信息。

    Returns:
        0 表示不匹配；1-5 表示由前缀到精确匹配的优先级。
    """
    name = item["name"].casefold()
    version = item["version"].casefold()
    if target_name == name:
        if not target_version:
            return 4
        if target_version == version:
            return 5
        return 3 if version.startswith(target_version) else 0
    if not name.startswith(target_name):
        return 0
    if not target_version:
        return 2
    if target_version == version:
        return 3
    return 1 if version.startswith(target_version) else 0


def _match_candidate(kind: str, requested: str, items: list[dict[str, str]]) -> str:
    """把兼容字段的模板名精确匹配到唯一候选，返回 ``名称@版本``。

    Args:
        kind: 模板类别（用于错误信息）。
        requested: 用户输入（``名称`` 或 ``名称@版本``）。
        items: 该类别的候选列表。

    Returns:
        候选取值 ``名称@版本``。

    Raises:
        Blocked: 无匹配候选或多个候选匹配。
    """
    matches = []
    for item in items:
        full = item["name"] + "@" + item["version"]
        if requested in (item["name"], full):
            matches.append(full)
    matches = list(dict.fromkeys(matches))
    if not matches:
        raise Blocked("unknown_template: " + kind + ":" + requested)
    if len(matches) > 1:
        raise Blocked("ambiguous_template: " + kind + ":" + requested)
    return matches[0]


def _is_unchanged(
    config_plan: list[dict[str, Any]],
    schema_is_fresh: bool,
    selected: dict[str, str | None],
) -> bool:
    """判断本次初始化是否会改变磁盘状态（幂等判定）。

    Args:
        config_plan: 配置播种计划。
        schema_is_fresh: schema.yaml 是否由本次新建或强制覆盖。
        selected: 模板选择结果。

    Returns:
        真表示所有配置已存在且内容一致、无需写模板选择。
    """
    if any(item["action"] != "keep" for item in config_plan):
        return False
    if schema_is_fresh and any(selected.get(kind) for kind in SELECTABLE_KINDS):
        return False
    return True


def _backup_overwritten(
    base: Path, project: Path, config_plan: list[dict[str, Any]]
) -> str | None:
    """把即将被覆盖的配置原样备份到基地 backups 下。

    Args:
        base: 用户级基地目录。
        project: 项目骨架目录。
        config_plan: 配置播种计划。

    Returns:
        备份目录文本；无文件需要覆盖时为 None。

    Raises:
        OSError: 备份写入失败。
    """
    import installation  # 延迟导入：备份目录常量来自 installation

    overwritten = [item for item in config_plan if item["action"] == "overwrite"]
    if not overwritten:
        return None
    backup = base / installation.BACKUPS_DIR_NAME / (
        INIT_BACKUP_PREFIX + str(time.time_ns())
    )
    for item in overwritten:
        source = project / item["name"]
        if source.is_file():
            save(backup / item["name"], source.read_bytes())
    return str(backup)


def _write_configs(
    project: Path,
    config_plan: list[dict[str, Any]],
    selected: dict[str, str | None],
    schema_is_fresh: bool,
) -> None:
    """写项目骨架与需播种的配置，并把模板选择写入 schema.yaml。

    Args:
        project: 项目骨架目录。
        config_plan: 配置播种计划。
        selected: 模板选择结果。
        schema_is_fresh: schema.yaml 是否由本次新建或强制覆盖。

    Raises:
        OSError: 建目录或写文件失败。
    """
    project.mkdir(parents=True, exist_ok=True)
    for item in config_plan:
        if item["action"] == "keep":
            continue
        data = item["data"]
        if item["name"] == SCHEMA_TARGET and schema_is_fresh:
            data = _inject_templates(data, selected)
        save(Path(item["path"]), data)


def _inject_templates(data: bytes, selected: dict[str, str | None]) -> bytes:
    """把模板选择写进 schema.yaml 的 ``templates`` 段（保留样例其余内容）。

    Args:
        data: schema 样例的原始字节（UTF-8）。
        selected: ``{类别: 名称@版本 或 None}``。

    Returns:
        替换 ``templates`` 三个键后的字节；某类别未选定时写 ``null``。

    Notes:
        只替换 ``prd`` / ``dev`` / ``test`` 后面紧跟 ``null`` 的行，避免误伤
        schema.json 等其它内容；值用双引号包裹，保证 ``名称@版本`` 是合法 YAML 标量。
    """
    text = data.decode("utf-8")

    def replace(match: re.Match[str]) -> str:
        key = match.group("key")
        value = selected.get(key)
        rendered = "null" if value is None else '"' + value + '"'
        return match.group("indent") + key + ": " + rendered

    return TEMPLATE_VALUE.sub(replace, text).encode("utf-8")
