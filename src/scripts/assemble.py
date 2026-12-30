"""成品组装：正文 + 角色取值 + 工具格式 → 目标工具的 agent 成品文件。

调用：``installation``（install / update）逐个工具调用本模块；``doctor`` 可用 ``render`` 反查结构。
输入：``agents/<名>.md`` 正文（纯 Markdown、无 frontmatter）+ ``agents/header-spec.yaml``
      （角色取值层，经 ``adapters.resolve_header`` 映射）+ ``adapters/<tool>/manifest.yaml``
      （工具格式层：``format`` / ``field_map`` / ``fixed`` / ``body_field`` / ``discovery``）。
输出：``assemble_agent`` → ``{agent, tool, path, content, downgrades}``；
      ``assemble_all`` → 按 header-spec 声明顺序的成品清单；``write_products`` → 已写路径清单。
      CodeBuddy 5.0 的 primary 角色额外产出 manual 插件包三文件（agent md / plugin.json / settings.json）。

两种成品：

- ``md``：``---\\n<yaml frontmatter>\\n---\\n\\n<正文>``；frontmatter 字段顺序 = ``field_map``
  声明顺序 + ``fixed``，保证同一输入多次组装字节一致（否则 update 会误判为人工改动）。
- ``toml``：``name`` / ``description`` 等字段平铺，正文写入 ``body_field``（Codex 为
  ``developer_instructions``），用三引号包裹并转义 ``"``、反斜杠与控制字符。

副作用：``write_products`` 按成品声明的路径写文件；其余函数只读、不联网。
归属与冲突（是否覆盖人工改动）不属本模块，由 ``installation`` 的归属清单判定。
"""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from pathlib import Path
from typing import Any

import yaml

import adapters
from common import Blocked, create_link, dir_hash, is_link, remove_link, save

SRC_DIR = Path(__file__).resolve().parent.parent
AGENTS_DIR = SRC_DIR / "agents"
SKILLS_DIR = SRC_DIR / "skills"

BODY_SUFFIX = ".md"
SKILL_ENTRY_NAME = "SKILL.md"
MARKDOWN_FORMAT = "md"
TOML_FORMAT = "toml"
# manual 插件版本号：发布包 VERSION + 内容哈希。CodeBuddy 按「插件名/版本」缓存插件，
# 且 directory 类型 marketplace 不自动刷新；版本号不变时正文改动不会重建缓存。
PLUGIN_VERSION_HASH_LENGTH = 12
# skill 成品形态：canonical（整目录复制到唯一真相源）/ link（建链接指向 canonical）。
CANONICAL_KIND = "canonical"
LINK_KIND = "link"
FRONTMATTER_DELIMITER = "---"
BODY_HEAD_SEPARATOR = "\n\n"
BODY_FRONTMATTER_MARK = "---"
# CodeBuddy manual 插件市场注册产品：共享可变文件，读现有+幂等合并，不纳入哈希归属。
MANUAL_MARKETPLACE_KIND = "manual-marketplace"

# 成品必备字段：description 恒必填；name 仅在 manifest 的 field_map 声明时必填
# （OpenCode V2 由文件路径推导 agent ID，成品不再写 name）。
REQUIRED_FIELDS = ("description",)
TOML_HEAD_FIELDS = ("name", "description")
# 路径安全：agent 名不得含分隔符，防拼出目录外的路径。
PATH_SEPARATORS = ("/", "\\", "..")
# TOML 裸键允许的字符集；不满足时按键名字符串输出。
BARE_KEY_PATTERN = re.compile(r"^[A-Za-z0-9_-]+$")
# 多行基本字符串允许原样保留的控制字符（其余需转义）。
ALLOWED_CONTROL_CHARS = frozenset({"\n", "\t"})
ESCAPED_CHARS = {"\\": "\\\\", '"': '\\"'}


def assemble_agent(
    manifest: dict[str, Any],
    header_spec: dict[str, Any],
    agent: str,
    body: str,
    home: Path | str | None = None,
) -> dict[str, Any]:
    """组装单个 agent 的成品（不写盘）。

    Args:
        manifest: 已校验的工具 manifest。
        header_spec: 已校验的角色取值层。
        agent: agent 名（须在 header-spec 中声明）。
        body: 正文全文（纯 Markdown，无 frontmatter）。
        home: 用户主目录；为空时取 ``Path.home()``（测试必须注入）。

    Returns:
        ``{"agent", "tool", "path", "content", "downgrades"}``；``path`` 为发现目录下的成品路径。

    Raises:
        Blocked: agent 名非法、正文缺失或自带 frontmatter、字段映射失败、必需字段缺失。
    """
    _validate_agent_name(agent)
    resolved = adapters.resolve_header(manifest, header_spec, agent)
    fields = resolved["fields"]
    content = render(manifest, fields, body)
    directory = adapters.discovery_dir(manifest, "user", home)
    return {
        "agent": agent,
        "tool": str(manifest.get("tool")),
        "path": directory / (agent + str(manifest["extension"])),
        "content": content,
        "downgrades": resolved["downgrades"],
    }


def _json_text(payload: dict[str, Any]) -> str:
    """把插件 JSON 序列化为稳定的 UTF-8 文本（用于哈希与写盘）。"""
    return json.dumps(payload, ensure_ascii=False, indent=2) + "\n"


def _plugin_version(agents_dir: Path | str | None) -> str:
    """插件版本号取发布包 VERSION；缺失时回退到 1.0.0。"""
    base = Path(agents_dir).parent if agents_dir is not None else SRC_DIR
    version_file = base / "VERSION"
    if version_file.is_file():
        text = version_file.read_text(encoding="utf-8").strip()
        if text:
            return text
    return "1.0.0"


def _content_version(base: str, content: str) -> str:
    """把发布包版本与插件正文绑定，正文变化即产生新的插件版本号。

    Args:
        base: 发布包 VERSION（如 ``0.1.0``）。
        content: 插件 agent 成品全文，参与哈希。

    Returns:
        ``<base>+<哈希前缀>`` 形态的版本号，如 ``0.1.0+a1b2c3d4e5f6``。
    """
    digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
    return f"{base}+{digest[:PLUGIN_VERSION_HASH_LENGTH]}"


def assemble_manual_plugin(
    manifest: dict[str, Any],
    header_spec: dict[str, Any],
    agent: str,
    body: str,
    home: Path | str | None = None,
    version: str | None = None,
) -> list[dict[str, Any]]:
    """为声明了 manual 插件输出的 primary 角色生成三文件插件包。

    返回的每个产品都带唯一 ``agent`` 标签和 ``manualAgent`` 字段，
    便于归属清单按单文件登记、安装报告汇总手动启用提示。

    Args:
        manifest: 已校验的工具 manifest。
        header_spec: 已校验的角色取值层。
        agent: agent 名。
        body: 正文全文（纯 Markdown，无 frontmatter）。
        home: 用户主目录；为空时取 ``Path.home()``（测试必须注入）。
        version: 发布包 VERSION；为空时由发布包根目录读取。

    Returns:
        manual 插件三文件成品清单（agent md / settings.json / plugin.json）。

    Raises:
        Blocked: agent 名非法。
    """
    declared = manifest.get("manual_agents")
    if not adapters.manual_agents_supported(manifest):
        return []
    role = (header_spec.get("agents") or {}).get(agent) or {}
    modes = [str(mode) for mode in (declared.get("modes") or [])]
    if str(role.get("mode") or "") not in modes:
        return []
    if not adapters.manual_agent_role_enabled(manifest, role):
        return []
    _validate_agent_name(agent)

    resolved = adapters.resolve_header(manifest, header_spec, agent)
    fields = dict(resolved["fields"])
    for key in ((declared.get("frontmatter") or {}).get("omit") or []):
        fields.pop(str(key), None)
    manual_manifest = dict(manifest)
    manual_manifest["fixed"] = {}
    agent_content = render(manual_manifest, fields, body)

    plugin = declared["plugin"]
    root = adapters.manual_agents_dir(manifest, "user", home) / agent
    extension = str(manifest["extension"])
    rel_agent = Path(str(plugin["agents_dir"])) / (agent + extension)
    rel_settings = Path(str(plugin["settings_file"]))
    rel_manifest = Path(str(plugin["manifest_dir"])) / str(plugin["manifest_file"])

    plugin_payload = {
        "name": agent,
        "version": _content_version(
            str(version or _plugin_version(None)), agent_content
        ),
        "description": str(fields.get("description") or role.get("description") or ""),
        "author": {"name": str(plugin.get("author") or "CodeBuddy Custom Agent")},
        "agents": ["./" + rel_agent.as_posix()],
        "keywords": [str(key) for key in (plugin.get("keywords") or [])],
    }
    settings_payload = {str(plugin["settings_agent_key"]): agent}

    def product(rel: Path, content: str, kind: str) -> dict[str, Any]:
        return {
            "agent": f"{agent}@manual:{rel.as_posix()}",
            "tool": str(manifest.get("tool")),
            "path": root / rel,
            "content": content,
            "downgrades": [],
            "kind": kind,
            "manualAgent": agent,
            "enabledHint": str(
                declared.get("enabled_hint") or "<name>@manual-agents"
            ).replace("<name>", agent),
        }

    return [
        product(rel_agent, agent_content, "manual-agent"),
        product(rel_settings, _json_text(settings_payload), "manual-settings"),
        product(rel_manifest, _json_text(plugin_payload), "manual-plugin-manifest"),
    ]


def assemble_all(
    manifest: dict[str, Any],
    header_spec: dict[str, Any],
    agents_dir: Path | str | None = None,
    home: Path | str | None = None,
    agents: Any = None,
) -> list[dict[str, Any]]:
    """组装一个工具下的全部（或指定）agent 成品。

    Args:
        manifest: 已校验的工具 manifest。
        header_spec: 已校验的角色取值层。
        agents_dir: 正文目录；为空时取发布包 ``agents/``。
        home: 用户主目录；为空时取 ``Path.home()``（测试必须注入）。
        agents: 指定 agent 名序列；为空时取 header-spec 声明的全部 agent。

    Returns:
        成品清单，顺序与 header-spec 声明顺序一致。

    Raises:
        Blocked: 指定了未声明的 agent，或某个正文文件缺失。
    """
    declared = adapters.declared_agents(header_spec)
    selected = list(agents) if agents else declared
    unknown = [agent for agent in selected if agent not in declared]
    if unknown:
        raise Blocked("header_spec_missing_agent: " + ",".join(unknown))
    version = _plugin_version(agents_dir)
    products: list[dict[str, Any]] = []
    for agent in selected:
        body = read_body(agent, agents_dir)
        products.append(assemble_agent(manifest, header_spec, agent, body, home))
        products.extend(
            assemble_manual_plugin(
                manifest, header_spec, agent, body, home, version=version
            )
        )
    return products


def assemble_manual_marketplace(
    manifest: dict[str, Any],
    header_spec: dict[str, Any],
    products: list[dict[str, Any]],
    home: Path | str | None = None,
) -> dict[str, Any] | None:
    """把本轮 dualRegister 插件幂等注册进 CodeBuddy marketplace.json。

    读取现有文件（存在且结构合法则复用顶层字段与 plugins[]，否则用骨架），
    对本轮该工具下的每个 manualAgent 按 name upsert，保留其它条目不被覆盖。
    """
    declared = (manifest.get("manual_agents") or {}).get("marketplace")
    if not adapters.manual_agents_supported(manifest) or not isinstance(declared, dict):
        return None
    tool = str(manifest.get("tool"))
    agents = sorted(
        {
            str(product["manualAgent"])
            for product in products
            if product.get("manualAgent") and product.get("tool") == tool
        }
    )
    if not agents:
        return None
    path = adapters.manual_marketplace_file(manifest, home)
    payload: dict[str, Any] = {
        "name": str(declared.get("name") or "manual-agents"),
        "description": str(
            declared.get("description") or "Manual agents marketplace (local)"
        ),
        "plugins": [],
    }
    if path.is_file():
        try:
            current = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(current, dict) and isinstance(current.get("plugins"), list):
                payload = {
                    "name": str(current.get("name") or payload["name"]),
                    "description": str(
                        current.get("description") or payload["description"]
                    ),
                    "plugins": [
                        entry for entry in current["plugins"] if isinstance(entry, dict)
                    ],
                }
        except (OSError, json.JSONDecodeError):
            pass  # 损坏或不可读时以骨架重建，避免阻断安装
    by_name = {str(entry.get("name")): entry for entry in payload["plugins"]}
    prefix = str(declared.get("source_prefix") or "./plugins/")
    roles = header_spec.get("agents") or {}
    for agent in agents:
        by_name[agent] = {
            "name": agent,
            "source": prefix + agent,
            "description": str((roles.get(agent) or {}).get("description") or ""),
        }
    payload["plugins"] = [by_name[name] for name in sorted(by_name)]
    return {
        "agent": "manual-marketplace",
        "tool": tool,
        "path": path,
        "content": _json_text(payload),
        "downgrades": [],
        "kind": MANUAL_MARKETPLACE_KIND,
        "shared": True,
    }


def read_body(agent: str, agents_dir: Path | str | None = None) -> str:
    """读取某个 agent 的正文。

    Args:
        agent: agent 名。
        agents_dir: 正文目录；为空时取发布包 ``agents/``。

    Returns:
        正文全文（UTF-8）。

    Raises:
        Blocked: 正文文件不存在。
        OSError: 文件不可读。
    """
    _validate_agent_name(agent)
    base = Path(agents_dir) if agents_dir is not None else AGENTS_DIR
    path = base / (agent + BODY_SUFFIX)
    if not path.is_file():
        raise Blocked("assemble_missing_body: " + str(path))
    return path.read_text(encoding="utf-8")


def render(manifest: dict[str, Any], fields: dict[str, Any], body: str) -> str:
    """按 manifest 声明的格式把字段与正文渲染成成品文本。

    Args:
        manifest: 已校验的工具 manifest。
        fields: ``adapters.map_role`` 产出的工具字段字典。
        body: 正文全文（纯 Markdown）。

    Returns:
        成品文件全文（Markdown 含 frontmatter，TOML 含正文字段）。

    Raises:
        Blocked: 格式未登记、必需字段缺失、正文为空或自带 frontmatter、字段类型无法序列化。
    """
    text = _normalize_body(body)
    _validate_fields(manifest, fields)
    ordered = ordered_fields(manifest, fields)
    if manifest["format"] == MARKDOWN_FORMAT:
        return _render_markdown(ordered, text)
    if manifest["format"] == TOML_FORMAT:
        return _render_toml(manifest, ordered, text)
    raise Blocked("adapter_invalid_manifest: format=" + str(manifest.get("format")))


def ordered_fields(
    manifest: dict[str, Any], fields: dict[str, Any]
) -> list[tuple[str, Any]]:
    """按稳定顺序排列成品头部字段。

    Args:
        manifest: 已校验的工具 manifest。
        fields: 工具字段字典。

    Returns:
        ``(字段名, 取值)`` 序列：先按 ``field_map`` 声明顺序取已产出的字段，
        再补未在 ``field_map`` 中声明的字段（保证不丢），最后追加 ``fixed``。
    """
    pairs: list[tuple[str, Any]] = []
    seen: set[str] = set()
    for key in manifest.get("field_map", {}).values():
        name = str(key)
        if name in fields and name not in seen:
            pairs.append((name, fields[name]))
            seen.add(name)
    for name, value in fields.items():
        if name not in seen:
            pairs.append((name, value))
            seen.add(name)
    for name, value in (manifest.get("fixed") or {}).items():
        pairs.append((str(name), value))
    return pairs


def write_products(
    products: list[dict[str, Any]], dry_run: bool = False
) -> list[Path]:
    """把成品写入各自发现目录。

    Args:
        products: ``assemble_agent`` / ``assemble_all`` 的返回值。
        dry_run: 为真时只返回目标路径，不写任何文件。

    Returns:
        目标路径清单（顺序与入参一致）。

    Raises:
        OSError: 目录无法创建或文件无法写入。
    """
    paths: list[Path] = []
    for product in products:
        path = Path(product["path"])
        paths.append(path)
        if dry_run:
            continue
        save(path, str(product["content"]))
    return paths


def assemble_skills(
    manifest: dict[str, Any],
    skills_root: Path | str,
    home: Path | str | None = None,
    canonical_root: Path | str | None = None,
) -> list[dict[str, Any]]:
    """组装某工具下全部 skill 的目录复制/链接计划（不写盘）。

    canonical 模式的工具（如 codex）目标是 canonical 目录本身；link 模式的工具
    目标是其发现目录下的链接，``linkTo`` 指向 canonical 下同名目录。

    Args:
        manifest: 已校验的工具 manifest。
        skills_root: 发布包 ``skills/`` 目录。
        home: 用户主目录；为空时取 ``Path.home()``（测试必须注入）。
        canonical_root: canonical skill 根目录；为空时取工具自身的发现目录
            （兼容未引入 canonical 的调用）。

    Returns:
        ``[{skill, tool, path, source, hash, kind, canonical, linkTo?}]``；
        工具不支持 skill 时返回空列表。

    Raises:
        Blocked: skill 目录含路径分隔符，或缺少 SKILL.md。
    """
    if not adapters.skill_supported(manifest):
        return []
    base = Path(skills_root)
    if not base.is_dir():
        return []
    mode = adapters.skill_discovery_mode(manifest)
    directory = adapters.skill_discovery_dir(manifest, "user", home)
    canonical = Path(canonical_root) if canonical_root is not None else directory
    tool = str(manifest.get("tool"))
    products: list[dict[str, Any]] = []
    for source in sorted(base.iterdir()):
        if not source.is_dir():
            continue
        name = source.name
        if not name or any(sep in name for sep in PATH_SEPARATORS):
            raise Blocked("invalid_skill_name: " + str(name))
        if not (source / SKILL_ENTRY_NAME).is_file():
            raise Blocked("skill_missing_entry: " + name + "/" + SKILL_ENTRY_NAME)
        product = {
            "skill": name,
            "tool": tool,
            "path": (canonical if mode == CANONICAL_KIND else directory) / name,
            "source": source,
            "hash": dir_hash(source),
            "kind": mode,
            "canonical": str(canonical / name),
        }
        if mode == LINK_KIND:
            product["linkTo"] = canonical / name
        products.append(product)
    return products


def write_skills(
    products: list[dict[str, Any]], dry_run: bool = False
) -> list[Path]:
    """把 skill 目录落地：canonical 整目录复制、link 建链接指向 canonical。

    canonical 先删除目标目录再复制，保证目标与源字节一致（升级无残留）；
    link 只移除旧链接（绝不 rmtree 可能是 link 的路径）再建新链接。

    Args:
        products: ``assemble_skills`` 的返回值。
        dry_run: 为真时只返回目标路径，不写任何文件。

    Returns:
        目标目录路径清单（顺序与入参一致）。

    Raises:
        Blocked: link 目标位置被非链接的实体目录占用（拒绝覆盖他人目录）。
        OSError: 目录无法删除、复制或链接创建失败。
    """
    paths: list[Path] = []
    for product in products:
        path = Path(product["path"])
        paths.append(path)
        if dry_run:
            continue
        if product.get("kind") == LINK_KIND:
            remove_link(path)
            if path.exists():
                if product.get("adopt"):
                    # 规划阶段已核实为与发布源字节一致的无归属旧副本，移除后建链
                    if path.is_dir():
                        shutil.rmtree(path)
                    else:
                        path.unlink()
                else:
                    raise Blocked("skill_link_path_occupied: " + str(path))
            create_link(path, Path(product["linkTo"]))
        else:
            if is_link(path):
                remove_link(path)
            elif path.is_dir():
                shutil.rmtree(path)
            shutil.copytree(Path(product["source"]), path)
    return paths


def _validate_agent_name(agent: str) -> None:
    """校验 agent 名可安全拼进文件路径。

    Args:
        agent: agent 名。

    Raises:
        Blocked: 名称为空、含路径分隔符或为上层目录。
    """
    if not agent or any(separator in agent for separator in PATH_SEPARATORS):
        raise Blocked("invalid_agent_name: " + str(agent))


def _validate_fields(manifest: dict[str, Any], fields: dict[str, Any]) -> None:
    """校验成品必备字段存在。

    ``description`` 恒必填；``name`` 仅在 manifest 的 ``field_map`` 声明时必填，
    避免 OpenCode V2 成品（由文件路径推导 agent ID）被误判缺字段。

    Args:
        manifest: 已校验的工具 manifest。
        fields: 工具字段字典。

    Raises:
        Blocked: 缺 ``description``，或 field_map 声明了 ``name`` 却未产出。
    """
    required = list(REQUIRED_FIELDS)
    if "name" in (manifest.get("field_map") or {}):
        required.append("name")
    for name in required:
        if not fields.get(name):
            raise Blocked("adapter_missing_field: " + name)


def _normalize_body(body: str) -> str:
    """统一换行与结尾，并拒绝自带 frontmatter 的正文。

    Args:
        body: 正文全文。

    Returns:
        规范化后的正文（``\\n`` 结尾）。

    Raises:
        Blocked: 正文为空，或正文以 frontmatter 分隔符开头。
    """
    if not isinstance(body, str) or not body.strip():
        raise Blocked("assemble_empty_body")
    text = body.replace("\r\n", "\n").replace("\r", "\n").strip("\n")
    if text.lstrip().startswith(BODY_FRONTMATTER_MARK):
        raise Blocked("assemble_body_has_frontmatter")
    return text + "\n"


def _render_markdown(ordered: list[tuple[str, Any]], body: str) -> str:
    """渲染 Markdown 成品：YAML frontmatter + 空行 + 正文。

    Args:
        ordered: 已排序的头部字段。
        body: 规范化后的正文。

    Returns:
        成品全文。
    """
    frontmatter = yaml.safe_dump(
        dict(ordered), allow_unicode=True, sort_keys=False, default_flow_style=False
    )
    head = FRONTMATTER_DELIMITER + "\n" + frontmatter + FRONTMATTER_DELIMITER
    return head + BODY_HEAD_SEPARATOR + body


def _render_toml(
    manifest: dict[str, Any], ordered: list[tuple[str, Any]], body: str
) -> str:
    """渲染 TOML 成品：字段平铺 + 正文字段（三引号多行字符串）。

    Args:
        manifest: 已校验的工具 manifest（取 ``body_field``）。
        ordered: 已排序的头部字段。
        body: 规范化后的正文。

    Returns:
        成品全文。
    """
    body_field = str(manifest.get("body_field"))
    pairs = _toml_ordered(ordered)
    lines = [_toml_line(name, value) for name, value in pairs]
    lines.append(_toml_key(body_field) + ' = """\n' + _toml_multiline(body) + '"""')
    return "\n".join(lines) + "\n"


def _toml_ordered(ordered: list[tuple[str, Any]]) -> list[tuple[str, Any]]:
    """把 name / description 提到最前，其余保持既有顺序（TOML 惯例）。"""
    head = [(name, value) for name, value in ordered if name in TOML_HEAD_FIELDS]
    tail = [(name, value) for name, value in ordered if name not in TOML_HEAD_FIELDS]
    return head + tail


def _toml_key(name: str) -> str:
    """输出 TOML 键：裸键可用时用裸键，否则用带引号的字符串键。"""
    if BARE_KEY_PATTERN.match(name):
        return name
    return _toml_string(name)


def _toml_value(value: Any) -> str:
    """把 Python 值序列化为 TOML 值。

    Args:
        value: 待序列化的值。

    Returns:
        TOML 值文本。

    Raises:
        Blocked: 取值类型无法序列化（如 None、嵌套自定义对象）。
    """
    if isinstance(value, bool):
        return "true" if value else "false"
    if isinstance(value, (int, float)):
        return repr(value)
    if isinstance(value, str):
        return _toml_string(value)
    if isinstance(value, list):
        return "[" + ", ".join(_toml_value(item) for item in value) + "]"
    if isinstance(value, dict):
        items = ", ".join(
            _toml_key(str(key)) + " = " + _toml_value(item)
            for key, item in value.items()
        )
        return "{" + items + "}"
    raise Blocked("assemble_unsupported_value: " + type(value).__name__)


def _toml_string(text: str) -> str:
    """把单行文本输出为 TOML 基本字符串（转义引号、反斜杠与控制字符）。"""
    return '"' + _escape_toml(text, allow_newline=False) + '"'


def _toml_multiline(text: str) -> str:
    """把正文输出为 TOML 多行基本字符串的正文部分（保留换行与制表符）。"""
    return _escape_toml(text, allow_newline=True)


def _escape_toml(text: str, allow_newline: bool) -> str:
    """转义文本中的反斜杠、引号与不允许裸出现的控制字符。

    Args:
        text: 原始文本。
        allow_newline: 是否允许换行与制表符原样保留（多行字符串为真）。

    Returns:
        可直接放进基本字符串的文本（不含首尾引号）。
    """
    escaped = "".join(ESCAPED_CHARS.get(char, char) for char in text)
    result: list[str] = []
    for char in escaped:
        if allow_newline and char in ALLOWED_CONTROL_CHARS:
            result.append(char)
            continue
        if ord(char) < 0x20 or ord(char) == 0x7F:
            result.append("\\u%04X" % ord(char))
            continue
        result.append(char)
    return "".join(result)


def _toml_line(name: str, value: Any) -> str:
    """构造一行 ``键 = 值`` 文本，键名按需加引号。"""
    return _toml_key(name) + " = " + _toml_value(value)
