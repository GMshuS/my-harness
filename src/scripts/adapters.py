"""adapter 语义映射与能力降级：把角色语义取值翻成目标工具的字段值。

调用：``assemble.py`` 组装成品时调用；``doctor`` 做结构自洽检查时复用同一实现。
输入：``adapters/<tool>/manifest.yaml``（工具格式层）与 ``agents/header-spec.yaml``
      （角色取值层）；两者都是数据文件，本模块只执行其中的声明。
输出：``map_role(manifest, role)`` →
      ``{"fields": {工具字段名: 字段值}, "downgrades": [{field, from, to, reason}]}``。

数据化原则：本模块不含任何 ``if tool == "..."`` 式分支——工具差异全部写在 manifest 的
``field_map`` / ``tools`` / ``downgrade`` 段；新增工具只需加一份 manifest。
降级原则：命中 ``downgrade`` 策略后不静默丢弃，取值发生变化一律进 ``downgrades[]``
回报，供 install 报告与 doctor 解释；同值映射不算降级。

副作用：只读，不写任何文件，不联网。
依赖：PyYAML 由基地 .venv 提供，仅在读取数据时延迟导入。
"""

from __future__ import annotations

import re
from collections.abc import Sequence
from pathlib import Path
from typing import Any, Callable

from common import Blocked

# PyYAML 仅在 _load_yaml 读取数据时用到，顶层保持零第三方依赖。

SRC_DIR = Path(__file__).resolve().parent.parent
ADAPTERS_DIR = SRC_DIR / "adapters"
HEADER_SPEC_PATH = SRC_DIR / "agents" / "header-spec.yaml"

MANIFEST_SCHEMA = "adapter-manifest/v1"
HEADER_SPEC_SCHEMA = "header-spec/v1"
MANIFEST_NAME = "manifest.yaml"

FORMAT_EXTENSIONS: dict[str, str] = {"md": ".md", "toml": ".toml"}
SEMANTIC_FIELDS = ("name", "description", "mode", "temperature", "tools", "permission")
# description 是所有工具的公共必填项；name 仅在 manifest 的 field_map 声明时必填
# （OpenCode V2 由文件路径推导 agent ID，不再写 name）。
REQUIRED_FIELD_MAP = ("description",)
DISCOVERY_LEVELS = ("user", "project")
# skill 部署模式：canonical（读 canonical，零 link）/ link（建链接指向 canonical）。
SKILL_DISCOVERY_MODES = frozenset({"link", "canonical"})
PATH_SEPARATORS = ("/", "\\", "..")

MANIFEST_KEYS = (
    "schema",
    "tool",
    "format",
    "extension",
    "discovery",
    "skill_discovery",
    "field_map",
    "fixed",
    "tools",
    "downgrade",
    "capability",
)
# 可选 manifest 段：存在时须通过对应校验，不存在时保持旧工具行为不变。
OPTIONAL_MANIFEST_KEYS = ("manual_agents",)
# plugin_cache.registry_key_format 必须包含的占位符（键名 = 插件名@市场名）。
CACHE_KEY_PLACEHOLDERS = ("plugin", "marketplace")

# 每个语义字段允许的降级策略；策略名即 manifest 里 strategy 的取值域。
ALLOWED_STRATEGIES: dict[str, frozenset[str]] = {
    "name": frozenset({"keep", "omit"}),
    "mode": frozenset({"keep", "map", "omit"}),
    "temperature": frozenset({"keep", "band", "omit"}),
    "permission": frozenset({"keep", "path", "map", "rules", "omit"}),
    "tools": frozenset({"keep", "booleans", "csv", "list", "omit"}),
}

# permission 的 rules 策略：header-spec 的路径规则 → OpenCode V2 规则表。
# 按声明顺序原样展开（权限语义为「最后匹配者胜」，manifest 侧保持先宽后窄）。
PERMISSION_RULE_ACTIONS = (("edit", "edit"), ("bash", "shell"))
WILDCARD_RESOURCE = "*"

REASON_NO_TOOL_NAME = "本工具无对应工具名（manifest tools.names 为 null）"
NO_TOOL_NAME_POLICY: dict[str, Any] = {"reason": REASON_NO_TOOL_NAME}
_HOME_PREFIXES = ("~/", "~\\")
_OMITTED = object()

# --agent 匹配：仅允许「单段前缀 + 末尾通配星」，如 dev*；dev*code / *dev / dev** 均视为歧义。
AGENT_WILDCARD = "*"
AGENT_PREFIX_PATTERN = re.compile(r"^(?P<prefix>[^*]+)\*$")

Conversion = tuple[Any, list[dict[str, Any]]]
Converter = Callable[[dict[str, Any], dict[str, Any], dict[str, Any]], Conversion]


def available_tools(root: Path | str | None = None) -> list[str]:
    """列出可用的工具名。

    Args:
        root: adapter 数据目录；为空时取发布包 ``adapters/``。

    Returns:
        含 ``manifest.yaml`` 的工具目录名，按名称升序。
    """
    base = Path(root) if root is not None else ADAPTERS_DIR
    return sorted(path.parent.name for path in base.glob("*/" + MANIFEST_NAME))


def manifest_path(tool: str, root: Path | str | None = None) -> Path:
    """返回指定工具的 manifest 路径。

    Args:
        tool: 工具名（必须与 ``adapters/`` 下的目录名一致）。
        root: adapter 数据目录；为空时取发布包 ``adapters/``。

    Returns:
        manifest 文件路径。

    Raises:
        Blocked: 工具名含路径分隔符，或 manifest 不存在。
    """
    if not tool or any(separator in tool for separator in PATH_SEPARATORS):
        raise Blocked("invalid_tool_name: " + str(tool))
    base = Path(root) if root is not None else ADAPTERS_DIR
    path = base / tool / MANIFEST_NAME
    if not path.is_file():
        raise Blocked("adapter_missing_manifest: " + str(path))
    return path


def load_manifest(tool: str, root: Path | str | None = None) -> dict[str, Any]:
    """读取并校验指定工具的 manifest。

    Args:
        tool: 工具名。
        root: adapter 数据目录；为空时取发布包 ``adapters/``。

    Returns:
        已校验的 manifest 字典。

    Raises:
        Blocked: manifest 缺失、YAML 非法或结构不自洽。
        OSError: 文件不可读。
    """
    return read_manifest(manifest_path(tool, root))


def read_manifest(path: Path | str) -> dict[str, Any]:
    """读取任意路径的 manifest 并校验。

    Args:
        path: manifest 文件路径。

    Returns:
        已校验的 manifest 字典。

    Raises:
        Blocked: YAML 非法、非映射结构或结构不自洽。
        OSError: 文件不可读。
    """
    manifest = _load_yaml(Path(path))
    validate_manifest(manifest)
    return manifest


def load_header_spec(path: Path | str | None = None) -> dict[str, Any]:
    """读取并校验角色取值层。

    Args:
        path: header-spec 路径；为空时取发布包 ``agents/header-spec.yaml``。

    Returns:
        已校验的 header-spec 字典。

    Raises:
        Blocked: schema 标识不符或缺少 agents。
        OSError: 文件不可读。
    """
    target = Path(path) if path is not None else HEADER_SPEC_PATH
    spec = _load_yaml(target)
    if spec.get("schema") != HEADER_SPEC_SCHEMA:
        raise Blocked("invalid_header_spec: schema=" + str(spec.get("schema")))
    if not isinstance(spec.get("agents"), dict) or not spec["agents"]:
        raise Blocked("invalid_header_spec: missing_agents")
    return spec


def declared_agents(header_spec: dict[str, Any]) -> list[str]:
    """按声明顺序返回 header-spec 中的 agent 名。

    Args:
        header_spec: 已校验的 header-spec。

    Returns:
        agent 名列表（保持文件内顺序，便于产物顺序稳定）。
    """
    return list(header_spec.get("agents", {}))


def match_agents(
    declared: Sequence[str], requested: str | Sequence[str] | None
) -> tuple[str, ...]:
    """把 ``--agent`` 的取值解析为 header-spec 声明内的 agent 名。

    匹配规则（大小写不敏感）：精确名优先；``前缀*`` 命中全部同前缀声明；
    未指定时返回全部声明。仅允许末尾单个通配星，多段通配按歧义阻断。

    Args:
        declared: header-spec 声明的 agent 名（按声明顺序）。
        requested: 逗号分隔字符串、匹配词序列或 None（组装全部）。

    Returns:
        命中 agent 名元组，保持 ``declared`` 的声明顺序并去重。

    Raises:
        Blocked: 出现多段通配（``ambiguous_agent``）或没有任何声明命中
            （``unknown_agent``）。
    """
    if requested is None or requested == "":
        return tuple(declared)
    tokens = _agent_tokens(requested)
    if not tokens:
        return tuple(declared)
    lowered = [(name, name.lower()) for name in declared]
    selected: list[str] = []
    for token in tokens:
        needle = token.lower()
        if AGENT_WILDCARD in token:
            match = AGENT_PREFIX_PATTERN.match(token)
            if match is None:
                raise Blocked("ambiguous_agent: " + token)
            prefix = match.group("prefix").lower()
            hits = [name for name, lower in lowered if lower.startswith(prefix)]
        else:
            # 精确名优先，命中即止；大小写不敏感。
            hits = [name for name, lower in lowered if lower == needle]
        if not hits:
            raise Blocked("unknown_agent: " + token)
        for name in hits:
            if name not in selected:
                selected.append(name)
    return tuple(selected)


def _agent_tokens(requested: str | Sequence[str]) -> list[str]:
    """把 ``--agent`` 入参归一化为去空白的匹配词列表。

    Args:
        requested: 逗号分隔字符串或匹配词序列。

    Returns:
        去空白、丢弃空项后的匹配词列表。
    """
    raw = requested.split(",") if isinstance(requested, str) else list(requested)
    return [item.strip() for item in raw if item.strip()]


def role_of(header_spec: dict[str, Any], agent: str) -> dict[str, Any]:
    """取某个 agent 的角色语义取值。

    Args:
        header_spec: 已校验的 header-spec。
        agent: agent 名。

    Returns:
        该 agent 的角色取值字典。

    Raises:
        Blocked: header-spec 未声明该 agent。
    """
    agents = header_spec.get("agents", {})
    if agent not in agents:
        raise Blocked("header_spec_missing_agent: " + str(agent))
    return agents[agent]


def validate_manifest(manifest: dict[str, Any]) -> None:
    """校验 manifest 的结构、格式声明与降级策略是否自洽。

    Args:
        manifest: 已解析的 manifest。

    Raises:
        Blocked: 缺字段、format 与 extension 不一致、策略未登记或降级段不完整。
    """
    if not isinstance(manifest, dict):
        raise Blocked("adapter_invalid_manifest: 期望映射结构")
    for key in MANIFEST_KEYS:
        if key not in manifest:
            raise Blocked("adapter_missing_field: " + key)
    if manifest["schema"] != MANIFEST_SCHEMA:
        raise Blocked("adapter_invalid_manifest: schema=" + str(manifest["schema"]))
    _validate_format(manifest)
    for level in DISCOVERY_LEVELS:
        if not manifest["discovery"].get(level):
            raise Blocked("adapter_missing_field: discovery." + level)
    _validate_skill_discovery(manifest)
    for key in REQUIRED_FIELD_MAP:
        if key not in manifest["field_map"]:
            raise Blocked("adapter_missing_field: field_map." + key)
    for key in OPTIONAL_MANIFEST_KEYS:
        if key in manifest and manifest[key] is None:
            raise Blocked("adapter_invalid_manifest: " + key)
    if "manual_agents" in manifest:
        _validate_manual_agents(manifest)
    _validate_policies(manifest)


def map_role(manifest: dict[str, Any], role: dict[str, Any]) -> dict[str, Any]:
    """把一个角色语义取值映射成目标工具的字段值。

    Args:
        manifest: 已加载并校验的 manifest。
        role: header-spec 中某个 agent 的角色取值。

    Returns:
        ``{"fields": 字段字典, "downgrades": 降级清单}``；``fields`` 的键顺序与
        ``SEMANTIC_FIELDS`` 一致，保证 update 时 frontmatter 哈希稳定。

    Raises:
        Blocked: 角色取值缺字段、策略未登记，或策略所需的映射表缺少对应取值。
    """
    validate_manifest(manifest)
    for field in SEMANTIC_FIELDS:
        if field not in role:
            raise Blocked("adapter_missing_field: role." + field)
    fields: dict[str, Any] = {}
    downgrades: list[dict[str, Any]] = []
    for field in SEMANTIC_FIELDS:
        policy = manifest["downgrade"].get(field, {"strategy": "keep"})
        value, notes = _CONVERTERS[field](manifest, policy, role)
        downgrades.extend(notes)
        if value is _OMITTED:
            continue
        target = manifest["field_map"].get(field)
        if target is None:
            raise Blocked("adapter_missing_field: field_map." + field)
        fields[str(target)] = value
    return {"fields": fields, "downgrades": downgrades}


def resolve_header(
    manifest: dict[str, Any], header_spec: dict[str, Any], agent: str
) -> dict[str, Any]:
    """取角色取值并映射，供组装层一步拿到字段与降级清单。

    Args:
        manifest: 已加载并校验的 manifest。
        header_spec: 已校验的 header-spec。
        agent: agent 名。

    Returns:
        同 ``map_role`` 的返回值。

    Raises:
        Blocked: agent 未声明或映射失败。
    """
    return map_role(manifest, role_of(header_spec, agent))


def discovery_dir(
    manifest: dict[str, Any], level: str = "user", home: Path | str | None = None
) -> Path:
    """把 manifest 声明的发现目录解析成路径。

    Args:
        manifest: 已校验的 manifest。
        level: ``user`` 或 ``project``；本期只写 user 级，project 级仅登记。
        home: 用户主目录；为空时取 ``Path.home()``（测试必须注入，不得写真实主目录）。

    Returns:
        解析后的发现目录（``~`` 已展开；project 级相对路径原样返回）。

    Raises:
        Blocked: 该级别未在 manifest 中声明。
    """
    declared = (manifest.get("discovery") or {}).get(level)
    if not declared:
        raise Blocked("adapter_missing_field: discovery." + level)
    base = Path(home) if home is not None else Path.home()
    text = str(declared).strip().replace("\\", "/")
    if text in ("~", "~/"):
        return base
    if text.startswith("~/"):
        return base.joinpath(*[part for part in text[2:].split("/") if part])
    return Path(text)


def manual_agents_supported(manifest: dict[str, Any]) -> bool:
    """判断 manifest 是否声明 CodeBuddy 5.0 manual 插件包输出。"""
    return isinstance(manifest.get("manual_agents"), dict)


def manual_agent_role_enabled(
    manifest: dict[str, Any], role: dict[str, Any]
) -> bool:
    """判断角色是否显式声明参与双注册（默认字段 dualRegister）。"""
    declared = manifest.get("manual_agents") or {}
    flag = str(declared.get("roleFlag") or "dualRegister")
    return role.get(flag) is True


def manual_agents_dir(
    manifest: dict[str, Any], level: str = "user", home: Path | str | None = None
) -> Path:
    """把 manual_agents 声明的插件根解析成路径（口径同 discovery_dir）。"""
    declared = (manifest.get("manual_agents") or {}).get(level)
    if not declared:
        raise Blocked("adapter_missing_field: manual_agents." + level)
    base = Path(home) if home is not None else Path.home()
    text = str(declared).strip().replace("\\", "/")
    if text in ("~", "~/"):
        return base
    if text.startswith("~/"):
        return base.joinpath(*[part for part in text[2:].split("/") if part])
    return Path(text)


def manual_marketplace_file(
    manifest: dict[str, Any], home: Path | str | None = None
) -> Path:
    """解析 CodeBuddy manual 插件市场注册文件（marketplace.json）路径。"""
    declared = (manifest.get("manual_agents") or {}).get("marketplace")
    if not isinstance(declared, dict):
        raise Blocked("adapter_missing_field: manual_agents.marketplace")
    base = manual_agents_dir(manifest, "user", home).parent
    return base / str(declared["manifest_dir"]) / str(declared["manifest_file"])


def _expand_home(text: str, home: Path | str | None) -> Path:
    """把 ``~/`` 开头的声明路径解析到用户根（口径同 manual_agents_dir）。"""
    base = Path(home) if home is not None else Path.home()
    normalized = str(text).strip().replace("\\", "/")
    if normalized in ("~", "~/"):
        return base
    if normalized.startswith("~/"):
        return base.joinpath(*[part for part in normalized[2:].split("/") if part])
    return Path(normalized)


def manual_plugin_cache_dir(
    manifest: dict[str, Any], home: Path | str | None = None
) -> Path | None:
    """解析 CodeBuddy 插件缓存根目录；manifest 未声明 plugin_cache 时返回 None。"""
    declared = (manifest.get("manual_agents") or {}).get("plugin_cache")
    if not isinstance(declared, dict):
        return None
    return _expand_home(str(declared.get("cache_dir") or ""), home)


def manual_plugin_registry_file(
    manifest: dict[str, Any], home: Path | str | None = None
) -> Path | None:
    """解析 CodeBuddy 已安装插件注册表路径；未声明 plugin_cache 时返回 None。"""
    declared = (manifest.get("manual_agents") or {}).get("plugin_cache")
    if not isinstance(declared, dict):
        return None
    return _expand_home(str(declared.get("registry_file") or ""), home)


def manual_plugin_registry_key(
    manifest: dict[str, Any], plugin: str, marketplace: str
) -> str | None:
    """按 manifest 声明的键格式拼出注册表键；未声明 plugin_cache 时返回 None。"""
    declared = (manifest.get("manual_agents") or {}).get("plugin_cache")
    if not isinstance(declared, dict):
        return None
    fmt = str(declared.get("registry_key_format") or "")
    return fmt.format(plugin=plugin, marketplace=marketplace)


def skill_supported(manifest: dict[str, Any]) -> bool:
    """判断工具是否有原生 skill 发现目录。

    Args:
        manifest: 已校验的 manifest。

    Returns:
        ``skill_discovery.supported`` 为真时返回 True。
    """
    return bool((manifest.get("skill_discovery") or {}).get("supported"))


def skill_discovery_mode(manifest: dict[str, Any]) -> str:
    """返回 skill 部署模式：canonical（读 canonical，零 link）或 link（建链接）。

    缺省 ``link`` 以兼容未声明 mode 的旧 manifest / 合成测试清单。

    Args:
        manifest: 已校验的 manifest。

    Returns:
        ``link`` 或 ``canonical``。
    """
    return str((manifest.get("skill_discovery") or {}).get("mode") or "link")


def skill_discovery_dir(
    manifest: dict[str, Any], level: str = "user", home: Path | str | None = None
) -> Path:
    """把 manifest 声明的 skill 发现目录解析成路径。

    Args:
        manifest: 已校验的 manifest。
        level: ``user`` 或 ``project``；本期只写 user 级，project 级仅登记。
        home: 用户主目录；为空时取 ``Path.home()``（测试必须注入）。

    Returns:
        解析后的 skill 发现目录。

    Raises:
        Blocked: 工具不支持 skill，或该级别未声明。
    """
    declared = manifest.get("skill_discovery") or {}
    if not declared.get("supported"):
        raise Blocked("adapter_skill_unsupported: " + str(manifest.get("tool")))
    location = declared.get(level)
    if not location:
        raise Blocked("adapter_missing_field: skill_discovery." + level)
    base = Path(home) if home is not None else Path.home()
    text = str(location).strip().replace("\\", "/")
    if text in ("~", "~/"):
        return base
    if text.startswith("~/"):
        return base.joinpath(*[part for part in text[2:].split("/") if part])
    return Path(text)


def _validate_skill_discovery(manifest: dict[str, Any]) -> None:
    """校验 skill 发现目录声明：supported 必须为布尔值；为真时 user/project 必填。

    Args:
        manifest: 已解析的 manifest。

    Raises:
        Blocked: skill_discovery 结构非法、supported 非布尔或依赖字段缺失。
    """
    declared = manifest.get("skill_discovery")
    if not isinstance(declared, dict):
        raise Blocked("adapter_missing_field: skill_discovery")
    supported = declared.get("supported")
    if not isinstance(supported, bool):
        raise Blocked("adapter_invalid_manifest: skill_discovery.supported")
    mode = declared.get("mode", "link")
    if mode not in SKILL_DISCOVERY_MODES:
        raise Blocked("adapter_invalid_manifest: skill_discovery.mode")
    if supported:
        for level in DISCOVERY_LEVELS:
            if not declared.get(level):
                raise Blocked("adapter_missing_field: skill_discovery." + level)


def _validate_manual_agents(manifest: dict[str, Any]) -> None:
    """校验 CodeBuddy 5.0 manual 插件包声明的结构与路径安全。"""
    declared = manifest.get("manual_agents")
    if not isinstance(declared, dict):
        raise Blocked("adapter_invalid_manifest: manual_agents")
    for level in DISCOVERY_LEVELS:
        if not declared.get(level):
            raise Blocked("adapter_missing_field: manual_agents." + level)
    modes = declared.get("modes")
    if not isinstance(modes, list) or not modes or any(
        not isinstance(mode, str) or not mode for mode in modes
    ):
        raise Blocked("adapter_invalid_manifest: manual_agents.modes")
    role_flag = declared.get("roleFlag")
    if not isinstance(role_flag, str) or not role_flag:
        raise Blocked("adapter_missing_field: manual_agents.roleFlag")
    plugin = declared.get("plugin")
    if not isinstance(plugin, dict):
        raise Blocked("adapter_missing_field: manual_agents.plugin")
    for key in (
        "manifest_dir",
        "manifest_file",
        "agents_dir",
        "settings_file",
        "settings_agent_key",
    ):
        value = plugin.get(key)
        if not isinstance(value, str) or not value:
            raise Blocked("adapter_missing_field: manual_agents.plugin." + key)
        if any(sep in value for sep in PATH_SEPARATORS):
            raise Blocked("adapter_invalid_manifest: manual_agents.plugin." + key)
    frontmatter = declared.get("frontmatter")
    if not isinstance(frontmatter, dict):
        raise Blocked("adapter_missing_field: manual_agents.frontmatter")
    omit = frontmatter.get("omit")
    if not isinstance(omit, list) or any(not isinstance(key, str) for key in omit):
        raise Blocked("adapter_invalid_manifest: manual_agents.frontmatter.omit")
    if "enabled_hint" in declared and not isinstance(declared["enabled_hint"], str):
        raise Blocked("adapter_invalid_manifest: manual_agents.enabled_hint")
    marketplace = declared.get("marketplace")
    if marketplace is not None:
        if not isinstance(marketplace, dict):
            raise Blocked("adapter_invalid_manifest: manual_agents.marketplace")
        for key in ("manifest_dir", "manifest_file", "name", "source_prefix"):
            value = marketplace.get(key)
            if not isinstance(value, str) or not value:
                raise Blocked("adapter_missing_field: manual_agents.marketplace." + key)
    cache = declared.get("plugin_cache")
    if cache is not None:
        if not isinstance(cache, dict):
            raise Blocked("adapter_invalid_manifest: manual_agents.plugin_cache")
        for key in ("cache_dir", "registry_file", "registry_key_format"):
            value = cache.get(key)
            if not isinstance(value, str) or not value:
                raise Blocked("adapter_missing_field: manual_agents.plugin_cache." + key)
        placeholders = CACHE_KEY_PLACEHOLDERS
        fmt = str(cache["registry_key_format"])
        missing = [name for name in placeholders if "{" + name + "}" not in fmt]
        if missing:
            raise Blocked(
                "adapter_invalid_manifest: "
                "manual_agents.plugin_cache.registry_key_format missing "
                + ",".join(missing)
            )


def _load_yaml(path: Path) -> dict[str, Any]:
    """读取 YAML 文件，非映射结构按非法处理。

    Args:
        path: 文件路径。

    Returns:
        解析后的字典。

    Raises:
        Blocked: YAML 语法错误或根节点不是映射。
        OSError: 文件不可读。
    """
    import yaml  # 延迟导入：仅读取 manifest / header-spec 时需要

    try:
        value = yaml.safe_load(path.read_text(encoding="utf-8-sig"))
    except yaml.YAMLError as error:
        raise Blocked("invalid_yaml: " + str(path) + ": " + str(error)) from error
    if not isinstance(value, dict):
        raise Blocked("invalid_yaml: 期望映射结构: " + str(path))
    return value


def _validate_format(manifest: dict[str, Any]) -> None:
    """校验成品格式与扩展名一致，TOML 还必须声明正文字段名。

    Args:
        manifest: 已解析的 manifest。

    Raises:
        Blocked: format 未登记、extension 与 format 不符、TOML 缺 body_field。
    """
    fmt = manifest["format"]
    if fmt not in FORMAT_EXTENSIONS:
        raise Blocked("adapter_invalid_manifest: format=" + str(fmt))
    if manifest["extension"] != FORMAT_EXTENSIONS[fmt]:
        raise Blocked(
            "adapter_invalid_manifest: extension=" + str(manifest["extension"])
        )
    if fmt == "toml" and not manifest.get("body_field"):
        raise Blocked("adapter_missing_field: body_field")


def _validate_policies(manifest: dict[str, Any]) -> None:
    """校验降级策略的取值域与必要参数。

    ``name`` 为可选降级项：仅在 manifest 显式声明时校验（当前只允许 keep / omit）；
    ``mode`` / ``temperature`` / ``permission`` / ``tools`` 必须声明。

    Args:
        manifest: 已解析的 manifest。

    Raises:
        Blocked: 缺策略、策略未登记、省略无原因或档位/映射表缺失。
    """
    downgrade = manifest["downgrade"]
    for field in ("name", "mode", "temperature", "permission", "tools"):
        policy = downgrade.get(field)
        if policy is None and field == "name":
            continue
        if not isinstance(policy, dict) or not policy.get("strategy"):
            raise Blocked("adapter_missing_field: downgrade." + field)
        strategy = policy["strategy"]
        if strategy not in ALLOWED_STRATEGIES[field]:
            raise Blocked("adapter_unknown_strategy: " + field + "." + str(strategy))
        if strategy == "omit" and not policy.get("reason"):
            raise Blocked("adapter_missing_field: downgrade." + field + ".reason")
        if strategy == "band" and not policy.get("bands"):
            raise Blocked("adapter_missing_field: downgrade." + field + ".bands")
        if strategy == "map" and not (policy.get("map") or policy.get("level_map")):
            raise Blocked("adapter_missing_field: downgrade." + field + ".map")
        if strategy == "rules" and not policy.get("level_map"):
            raise Blocked(
                "adapter_missing_field: downgrade." + field + ".level_map"
            )


def _convert_name(
    manifest: dict[str, Any], policy: dict[str, Any], role: dict[str, Any]
) -> Conversion:
    """name：keep 原样写入、omit 省略并回报（agent ID 由文件路径推导）。"""
    value = role["name"]
    if policy.get("strategy") == "omit":
        return _OMITTED, [_downgrade("name", value, None, policy)]
    return value, []


def _convert_description(
    manifest: dict[str, Any], policy: dict[str, Any], role: dict[str, Any]
) -> Conversion:
    """description：所有工具都原样接收。"""
    return role["description"], []


def _convert_mode(
    manifest: dict[str, Any], policy: dict[str, Any], role: dict[str, Any]
) -> Conversion:
    """mode：keep 原样、map 查表、omit 省略并回报。"""
    strategy = policy["strategy"]
    value = role["mode"]
    if strategy == "keep":
        return value, []
    if strategy == "omit":
        return _OMITTED, [_downgrade("mode", value, None, policy)]
    mapping = policy.get("map") or {}
    if value not in mapping:
        raise Blocked("adapter_missing_field: mode." + str(value))
    notes: list[dict[str, Any]] = []
    _record(notes, "mode", value, mapping[value], policy)
    return mapping[value], notes


def _convert_temperature(
    manifest: dict[str, Any], policy: dict[str, Any], role: dict[str, Any]
) -> Conversion:
    """temperature：keep 原样、band 按档位近似、omit 省略并回报。"""
    strategy = policy["strategy"]
    value = role["temperature"]
    if strategy == "keep":
        return value, []
    if strategy == "omit":
        return _OMITTED, [_downgrade("temperature", value, None, policy)]
    for band in policy.get("bands", []):
        if value <= band["max"]:
            notes: list[dict[str, Any]] = []
            _record(notes, "temperature", value, band["value"], policy)
            return band["value"], notes
    raise Blocked("adapter_missing_field: temperature." + str(value))


def _convert_permission(
    manifest: dict[str, Any], policy: dict[str, Any], role: dict[str, Any]
) -> Conversion:
    """permission：path 保留路径规则、rules 展开规则表、map 按级别降级、omit 省略。"""
    strategy = policy["strategy"]
    permission = role["permission"]
    if strategy == "keep":
        return permission, []
    if strategy == "path":
        return _path_rules(permission), []
    if strategy == "rules":
        return _permission_rules(permission, policy)
    if strategy == "omit":
        level = permission.get("level")
        return _OMITTED, [_downgrade("permission", level, None, policy)]
    level = permission.get("level")
    level_map = policy.get("level_map") or {}
    if level not in level_map:
        raise Blocked("adapter_missing_field: permission.level." + str(level))
    notes: list[dict[str, Any]] = []
    _record(notes, "permission", level, level_map[level], policy)
    return level_map[level], notes


def _convert_tools(
    manifest: dict[str, Any], policy: dict[str, Any], role: dict[str, Any]
) -> Conversion:
    """tools：booleans 布尔开关、csv/list 工具名清单、omit 省略并回报。"""
    strategy = policy["strategy"]
    selected = role.get("tools", {})
    if strategy == "keep":
        return dict(selected), []
    if strategy == "omit":
        enabled = [key for key, value in selected.items() if value]
        return _OMITTED, [_downgrade("tools", enabled, None, policy)]
    names = (manifest.get("tools") or {}).get("names") or {}
    if strategy == "booleans":
        return _boolean_tools(names, selected)
    if strategy in ("csv", "list"):
        return _named_tools(names, selected, strategy)
    raise Blocked("adapter_unknown_strategy: tools." + str(strategy))


def _path_rules(permission: dict[str, Any]) -> dict[str, Any]:
    """只保留路径级 edit / bash 规则；level 是语义抽象，不进成品。"""
    return {
        "edit": dict(permission.get("edit", {})),
        "bash": dict(permission.get("bash", {})),
    }


def _permission_rules(
    permission: dict[str, Any], policy: dict[str, Any]
) -> Conversion:
    """把路径级 edit / bash 规则展开为 ``[{action, resource, effect}]`` 规则表。

    ``permission.edit`` 展开为 ``action: edit``、``permission.bash`` 展开为
    ``action: shell``，``effect`` 原样沿用 allow / deny / ask；声明顺序即写入顺序
    （规则表语义为「最后匹配者胜」，与 header-spec 的先宽后窄一致）。
    某一组没有路径规则时只回退该组的一条通配规则（``action`` 取该组的具体动作、
    ``resource`` 取 ``*``），另一组已声明的路径规则保持不变。

    Args:
        permission: header-spec 中该 agent 的权限取值。
        policy: manifest 的 ``downgrade.permission`` 策略。

    Returns:
        ``(规则表, 降级清单)``。

    Raises:
        Blocked: 某组缺路径规则且 ``level_map`` 未覆盖该权限级别。
    """
    rules: list[dict[str, str]] = []
    for key, action in PERMISSION_RULE_ACTIONS:
        for resource, effect in (permission.get(key) or {}).items():
            rules.append(
                {
                    "action": action,
                    "resource": str(resource),
                    "effect": str(effect),
                }
            )
    level = permission.get("level")
    level_map = policy.get("level_map") or {}
    notes: list[dict[str, Any]] = []
    # 按组各自补齐：不能因另一组有规则就整组放弃，否则成品里会静默缺失一类权限。
    for _key, action in PERMISSION_RULE_ACTIONS:
        if any(rule["action"] == action for rule in rules):
            continue
        if level not in level_map:
            raise Blocked("adapter_missing_field: permission.level." + str(level))
        rules.append(
            {
                "action": action,
                "resource": WILDCARD_RESOURCE,
                "effect": str(level_map[level]),
            }
        )
        if not notes:
            _record(notes, "permission", level, level_map[level], policy)
    return rules, notes


def _boolean_tools(
    names: dict[str, Any], selected: dict[str, bool]
) -> Conversion:
    """布尔开关形式：{工具键: true/false}，本工具没有的能力不出现在成品里。"""
    result: dict[str, bool] = {}
    notes: list[dict[str, Any]] = []
    for key, enabled in selected.items():
        target = names.get(key)
        if target is None:
            if enabled:
                notes.append(
                    _downgrade("tools." + key, True, None, NO_TOOL_NAME_POLICY)
                )
            continue
        result[str(target)] = bool(enabled)
    return result, notes


def _named_tools(
    names: dict[str, Any], selected: dict[str, bool], style: str
) -> Conversion:
    """工具名清单形式：一个语义能力可展开为多个工具名，去重保序。"""
    collected: list[str] = []
    notes: list[dict[str, Any]] = []
    for key, enabled in selected.items():
        if not enabled:
            continue
        target = names.get(key)
        if target is None:
            notes.append(
                _downgrade("tools." + key, True, None, {"reason": REASON_NO_TOOL_NAME})
            )
            continue
        for name in target if isinstance(target, list) else [target]:
            if name not in collected:
                collected.append(str(name))
    return (",".join(collected) if style == "csv" else collected), notes


def _downgrade(
    field: str, before: Any, after: Any, policy: dict[str, Any]
) -> dict[str, Any]:
    """构造一条降级记录；manifest 未写原因时给出兜底说明，保证报告无空原因。"""
    reason = policy.get("reason") or "按 manifest 的 " + field + " 策略降级"
    return {
        "field": field,
        "from": before,
        "to": after,
        "reason": reason,
    }


def _record(
    notes: list[dict[str, Any]],
    field: str,
    before: Any,
    after: Any,
    policy: dict[str, Any],
) -> None:
    """仅在取值真的改变时记录降级，避免同值映射污染报告。"""
    if before != after:
        notes.append(_downgrade(field, before, after, policy))


_CONVERTERS: dict[str, Converter] = {
    "name": _convert_name,
    "description": _convert_description,
    "mode": _convert_mode,
    "temperature": _convert_temperature,
    "tools": _convert_tools,
    "permission": _convert_permission,
}
