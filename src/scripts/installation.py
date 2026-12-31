"""安装命令族：把发布包组装成工具发现目录成品并维护归属清单（基地只存状态）。

调用：``harness.py`` 的 ``install`` / ``update`` / ``uninstall`` / ``rollback`` 分派；
      ``doctor`` 复用 ``hash_issues`` 做归属一致性检查。
输入：发布包根目录（``VERSION`` / ``agents`` / ``adapters`` / ``templates`` / ``scripts``）、
      目标工具清单、``MY_HARNESS_HOME``（用户级根，语义等价于用户主目录，未设时取
      ``Path.home()``）、``MY_HARNESS_TOOL_HOME``（工具发现目录的用户根，未设时同上）。
输出：``install()`` → 安装摘要（版本 / 工具 / 基地 / 成品清单 / 降级 / 冲突 /
      备份路径 / 是否 dry-run）；``update()`` → 同 install 并附 ``mode=update``；
      ``uninstall()`` → 删除与保留清单；``rollback()`` → 恢复与删除清单。
归属清单：只存状态字段 ``{version, tools, assembly, skillsAssembly, installedAt}``；
      基地不再落盘发布包代码副本，``assembly`` 记录工具发现目录 agent 成品的路径与哈希，
      ``skillsAssembly`` 并列记录 skill 目录成品的路径与目录哈希；旧清单里的 ``files`` 段
      读取时忽略、写回时不再生成。
副作用：组装成品到工具发现目录、写备份与归属清单；``dry_run=True`` 只回计划清单不落盘。
安全：路径经 ``common.safe`` 校验，拒绝越界与符号链接；写前备份、写后按归属清单哈希自
      校验，中途失败按快照回退；uninstall 只删归属清单内哈希一致的文件，回退只认基地
      内 ``backups/`` 下的快照；不写明文密钥、不联网、不执行任何依赖安装命令。
归属语义：归属清单里的文件哈希不一致即视为人工改动，默认不覆盖（``Blocked``），
      ``force=True`` 才覆盖；不在归属清单里的同名文件视为他人文件，同样不接管。
"""

from __future__ import annotations

import json
import os
import shutil
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

import adapters
import assemble
from common import (
    Blocked,
    DecisionRequired,
    create_link,
    dir_hash,
    is_link,
    remove_link,
    safe,
    save,
    sha,
)

BASE_DIR_NAME = ".my-harness"
VENV_DIR_NAME = ".venv"
MANIFEST_NAME = "manifest.json"
MAINTENANCE_NAME = "MAINTENANCE"
BACKUPS_DIR_NAME = "backups"
LOGS_DIR_NAME = "logs"
VERSION_NAME = "VERSION"
AGENTS_DIR_NAME = "agents"
SKILLS_DIR_NAME = "skills"
ADAPTERS_DIR_NAME = "adapters"
TEMPLATES_DIR_NAME = "templates"
SCRIPTS_DIR_NAME = "scripts"
HEADER_SPEC_NAME = "header-spec.yaml"
HARNESS_MODULE = "harness.py"

HOME_ENV = "MY_HARNESS_HOME"
TOOL_HOME_ENV = "MY_HARNESS_TOOL_HOME"

# 备份快照的两个根：基地与工具发现目录的用户根。
ROOT_BASE = "base"
ROOT_TOOL = "tool"
# 全量卸载保留的目录：运行依赖、可追溯日志与手工回退快照。
PRESERVED_DIR_NAMES = frozenset({VENV_DIR_NAME, BACKUPS_DIR_NAME, LOGS_DIR_NAME})
FULL_UNINSTALL_HINT = "已保留 .venv，重装可直接复用；如需彻底清理请手动删除基地目录"
# CodeBuddy 按「插件名/版本」缓存 manual 插件，且 directory 类型 marketplace 不自动刷新；
# 版本号已随正文变化，但已安装的旧版本缓存仍需用户在 /plugin 面板刷新。
MANUAL_CACHE_REFRESH_HINT = (
    "manual 插件版本已随正文更新；若 CodeBuddy 仍加载旧内容，"
    "请在 /plugin 面板对相应插件执行卸载后重装以刷新缓存"
)
# 旧缓存目录已删除，但 IDE 运行中可能把内存里的旧 marketplace 状态写回。
MANUAL_RESTART_HINT = (
    "已清理 CodeBuddy 的旧 manual 插件缓存；请重启 CodeBuddy 使新版本生效"
)
UNSCOPED_UNINSTALL = "full"
PARTIAL_UNINSTALL = "partial"
UNINSTALL_SCOPES = (UNSCOPED_UNINSTALL, PARTIAL_UNINSTALL)
# 基地内参与备份快照的文件：只含归属清单自身（基地不再保存发布包代码副本）。
SNAPSHOT_BASE_FILES = (MANIFEST_NAME,)

CONFLICT_MANAGED = "managed_conflict"
CONFLICT_UNOWNED = "unowned_conflict"
# 归属清单 skillsAssembly 的保留键：记录 canonical 根目录（不作为工具遍历）。
CANONICAL_SKILLS_KEY = "_canonical"


@dataclass(frozen=True)
class InstallRequest:
    """install 的入参。

    Attributes:
        package: 发布包根目录（须含 VERSION / agents / adapters / templates / scripts）。
        tools: 目标工具名；为空时沿用基地归属清单里的工具，仍为空则要求人工显式指定。
        agents: 目标 agent 名或前缀；为空时组装 header-spec 声明的全部 agent。
        force: 覆盖人工改动过的受管文件与他人同名文件。
        dry_run: 只输出计划清单，不写任何文件（含备份）。
        base: 基地目录（``~/.my-harness`` 本身）；为空时按环境变量解析。
        tool_root: 工具发现目录的用户根（``~``）；为空时按环境变量解析。
    """

    package: Path
    tools: tuple[str, ...] = ()
    agents: tuple[str, ...] = ()
    force: bool = False
    dry_run: bool = False
    base: Path | None = None
    tool_root: Path | None = None


@dataclass(frozen=True)
class UninstallRequest:
    """uninstall 的入参。

    Attributes:
        base: 基地目录；为空时按环境变量解析。
        tool_root: 工具发现目录的用户根；为空时按环境变量解析。
        tools: 只卸载指定工具；为空表示卸载全部已装工具（并删除基地受管文件）。
        dry_run: 只输出计划清单，不删任何文件。
        scope: ``full`` 卸载全部工具并保留 .venv；``partial`` 仅卸载 ``tools``。
    """

    base: Path | None = None
    tool_root: Path | None = None
    tools: tuple[str, ...] = ()
    dry_run: bool = False
    scope: str = UNSCOPED_UNINSTALL


@dataclass(frozen=True)
class RollbackRequest:
    """rollback 的入参。

    Attributes:
        backup: 备份目录（必须位于 ``<基地>/backups/`` 下）。
        base: 基地目录；为空时按环境变量解析。
        dry_run: 只输出恢复计划，不写任何文件。
    """

    backup: Path
    base: Path | None = None
    dry_run: bool = False


def user_root(explicit: Path | str | None = None) -> Path:
    """解析“用户级根”（语义等价于用户主目录）。

    Args:
        explicit: 显式指定时原样使用（测试注入）。

    Returns:
        用户级根的绝对路径：优先显式值，其次 ``MY_HARNESS_HOME``，最后 ``Path.home()``。
    """
    if explicit is not None:
        return Path(explicit).resolve()
    override = os.environ.get(HOME_ENV)
    return Path(override).resolve() if override else Path.home().resolve()


def base_dir() -> Path:
    """返回用户级基地目录。

    Returns:
        ``<用户级根>/.my-harness`` 的绝对路径（未创建）。
    """
    return user_root() / BASE_DIR_NAME


def tool_home() -> Path:
    """返回工具发现目录的用户根。

    Returns:
        优先 ``MY_HARNESS_TOOL_HOME``，否则与基地使用同一用户级根，
        保证只注入一个变量即可让测试完全不触碰真实主目录。
    """
    override = os.environ.get(TOOL_HOME_ENV)
    return Path(override).resolve() if override else user_root()


def parse_tools(value: str | None) -> tuple[str, ...]:
    """把命令行 ``--tools a,b`` 解析成工具名元组。

    Args:
        value: 逗号分隔的工具名；为空表示未指定。

    Returns:
        去空白后的工具名元组（保持输入顺序，空项丢弃）。
    """
    if not value:
        return ()
    return tuple(item.strip() for item in value.split(",") if item.strip())


def parse_agents(value: str | None) -> tuple[str, ...]:
    """把命令行 ``--agent 名称|前缀`` 解析成匹配词元组。

    Args:
        value: 逗号分隔的 agent 名或前缀；为空表示未指定（组装全部）。

    Returns:
        去空白后的匹配词元组（保持输入顺序，空项丢弃）。
    """
    if not value:
        return ()
    return tuple(item.strip() for item in value.split(",") if item.strip())


def install_argv(request: InstallRequest) -> tuple[str, ...]:
    """把安装请求还原成引导层可复用的命令行参数。

    Args:
        request: 安装请求。

    Returns:
        以 ``install`` 开头、仅含显式给定字段的参数元组。
    """
    argv = ["install"]
    if request.tools:
        argv.extend(("--tools", ",".join(request.tools)))
    if request.agents:
        argv.extend(("--agent", ",".join(request.agents)))
    if request.package is not None:
        argv.extend(("--package", str(request.package)))
    if request.force:
        argv.append("--force")
    if request.dry_run:
        argv.append("--dry-run")
    return tuple(argv)


def prepare_install_runtime(
    request: InstallRequest,
    hooks: Any | None = None,
    *,
    base: Path | None = None,
    log: Callable[..., None] | None = None,
) -> dict[str, Any]:
    """准备 install / update 的运行时：缺失则建 venv，已存在则对齐依赖后 re-exec。

    Args:
        request: 安装请求；其显式字段用于还原 re-exec 参数。
        hooks: 引导执行点替身（测试注入）；为空时用真实执行点。
        base: 用户级基地目录；为空时依次取 ``request.base`` 与环境变量解析值。
        log: 阶段日志回调；为空时不打点（G-1）。

    Returns:
        ``{result, reason, data, exitCode}``；``result`` 取 bootstrap 的结果枚举。
    """
    import bootstrap  # 延迟导入：引导层为零第三方依赖模块

    chosen_base = base or request.base
    target_base = Path(chosen_base).resolve() if chosen_base else base_dir()
    active_hooks = hooks if hooks is not None else bootstrap.default_hooks()
    result = bootstrap.run_bootstrap(
        install_argv(request),
        target_base,
        active_hooks,
        align_existing=True,
    )
    phase = (
        "build_venv"
        if result.result == bootstrap.RESULT_BOOTSTRAPPED
        else "venv_ready"
    )
    emit_phase(log, phase, status=result.result, path=str(target_base))
    return {
        "result": result.result,
        "reason": result.reason,
        "data": result.data,
        "exitCode": result.exit_code,
    }


def load_manifest(base: Path | str) -> dict[str, Any]:
    """读取基地归属清单。

    Args:
        base: 基地目录。

    Returns:
        归属清单字典；清单不存在时返回空字典（表示尚未安装）。

    Raises:
        Blocked: 清单存在但无法解析或不是映射结构（损坏即阻断，不做猜测性修复）。
        OSError: 清单不可读。
    """
    path = Path(base) / MANIFEST_NAME
    if not path.is_file():
        return {}
    try:
        value = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise Blocked("damaged_manifest: " + str(path)) from error
    if not isinstance(value, dict):
        raise Blocked("damaged_manifest: " + str(path))
    return value


def hash_issues(base: Path | str, manifest: dict[str, Any]) -> list[dict[str, str]]:
    """列出归属清单里哈希不一致或已丢失的条目（不抛异常，供 doctor 汇总）。

    归属清单登记两类成品：``assembly``（agent 单文件）与 ``skillsAssembly``（skill 目录）。
    前者按文件哈希比对，后者按目录摘要比对；旧清单里的 ``files`` 段读取时忽略，
    不再参与哈希比对（基地代码副本的清理属人工步骤）。

    Args:
        base: 基地目录（用于兜底解析旧清单里的相对路径成品）。
        manifest: 归属清单（只读 ``assembly`` 与 ``skillsAssembly``）。

    Returns:
        ``[{scope, path, label, reason}]``：
        ``scope`` 恒为 ``tool``，``path`` 为成品绝对路径，
        ``label`` 用于拼阻断消息（``工具/agent``），
        ``reason`` 恒为 ``managed_conflict``（口径与 install 冲突报告一致）。
    """
    issues: list[dict[str, str]] = []
    for tool, agents in (manifest.get("assembly") or {}).items():
        for agent, info in (agents or {}).items():
            path = Path(str(info.get("path")))
            # 口径与 configuration._check_agents 一致：相对路径按基地目录兜底解析，
            # 否则会按当前工作目录误报 managed_conflict。
            if not path.is_absolute():
                path = Path(base) / path
            if not path.is_file() or sha(path.read_bytes()) != info.get("hash"):
                issues.append(
                    {
                        "scope": ROOT_TOOL,
                        "path": str(path),
                        "label": tool + "/" + agent,
                        "reason": CONFLICT_MANAGED,
                    }
                )
    for tool, skills in (manifest.get("skillsAssembly") or {}).items():
        if tool == CANONICAL_SKILLS_KEY:
            continue
        for skill, info in (skills or {}).items():
            path = Path(str(info.get("path")))
            # 口径与 configuration._check_skills 一致：相对路径按基地目录兜底解析，
            # 否则会按当前工作目录误报 managed_conflict。
            if not path.is_absolute():
                path = Path(base) / path
            if info.get("kind") == assemble.LINK_KIND:
                target = info.get("linkTo")
                ok = is_link(path) and (
                    not target or str(path.resolve()) == str(Path(target).resolve())
                )
            else:
                ok = path.is_dir() and not is_link(path) and dir_hash(path) == info.get("hash")
            if not ok:
                issues.append(
                    {
                        "scope": ROOT_TOOL,
                        "path": str(path),
                        "label": tool + "/" + skill,
                        "reason": CONFLICT_MANAGED,
                    }
                )
    return issues


def check_owned(base: Path | str, manifest: dict[str, Any]) -> None:
    """校验归属清单记录的文件仍与哈希一致。

    Args:
        base: 基地目录。
        manifest: 归属清单（只读 ``assembly``）。

    Raises:
        Blocked: 文件缺失或哈希不一致（视为人工改动），消息以 ``managed_conflict`` 开头。
    """
    issues = hash_issues(base, manifest)
    if issues:
        raise Blocked(CONFLICT_MANAGED + ": " + issues[0]["label"])


def emit_phase(
    log: Callable[..., None] | None, phase: str, **fields: Any
) -> None:
    """把阶段事件交给注入的日志回调；未注入时为空操作。

    Args:
        log: ``logging_setup.event`` 形态的回调；None 表示不需要日志。
        phase: 阶段名。
        **fields: 透传给回调的附加字段。
    """
    if log is not None:
        log(phase, **fields)


def install(
    request: InstallRequest, *, log: Callable[..., None] | None = None
) -> dict[str, Any]:
    """执行安装：校验源包 → 选工具 → 组装成品 → 写归属清单（基地不落盘代码）。

    Args:
        request: 安装入参（见 ``InstallRequest``）。
        log: 阶段日志回调；为空时不打点（G-1）。

    Returns:
        安装摘要字典，含 ``version`` / ``tools`` / ``base`` / ``files`` / ``fileCounts`` /
        ``agents`` / ``skills`` / ``skillsSkipped`` / ``manualSteps`` / ``downgrades`` /
        ``conflicts`` / ``backup`` / ``dryRun`` / ``unchanged``。``files`` 恒为空分节（基地只存状态）。
        ``skills`` 为已部署的 skill 目录成品，``skillsSkipped`` 为不支持 skill 的工具；
        ``manualSteps`` 只提示用户手动启用 manual 插件，不写用户级 settings.json。

    Raises:
        Blocked: 源包不完整、工具或 agent 未知或有歧义、清单损坏、维护标记残留、
            归属冲突（未加 force）。
        DecisionRequired: 首次安装未显式指定 ``--tools``（无 TTY 不猜）。
        OSError: 文件读写失败（已按快照回退后重新抛出）。
    """
    package = Path(request.package).resolve()
    version = _validate_package(package)
    emit_phase(log, "validate_package", path=str(package), status=version)
    base = Path(request.base).resolve() if request.base else base_dir()
    tool_root = Path(request.tool_root).resolve() if request.tool_root else tool_home()
    _require_no_maintenance(base)
    old = load_manifest(base)
    tools = _select_tools(request.tools, old, package / ADAPTERS_DIR_NAME)
    products = _assembly_products(package, tools, tool_root, agents=request.agents)
    emit_phase(log, "assemble", path=str(package / AGENTS_DIR_NAME))
    skill_products, skills_skipped = _skill_products(package, tools, tool_root)
    emit_phase(log, "assemble_skills", path=str(package / SKILLS_DIR_NAME))
    plan = _build_plan(old, products, skill_products)
    if plan["conflicts"] and not request.force and not request.dry_run:
        raise Blocked(_conflict_message(plan["conflicts"]))
    # 归属清单是累计归属集合：子集安装（--agent / --tools）只改写选中成品，
    # 不放弃旧清单里其它受管成品，否则卸载会留下孤儿文件。
    owned_tools = _owned_tools(tools, old)
    unchanged = _is_unchanged(old, plan, owned_tools, version)
    summary = _summary(version, tools, base, plan, products, skills_skipped)
    summary["dryRun"] = request.dry_run
    summary["unchanged"] = unchanged
    if request.dry_run or unchanged:
        summary["backup"] = None
        emit_phase(
            log, "plan_only", status="dry_run" if request.dry_run else "unchanged"
        )
        return summary
    summary.update(
        _commit(
            base,
            tool_root,
            version,
            products,
            owned_tools,
            plan,
            previous=old,
            skill_products=skill_products,
        )
    )
    pruned = _prune_stale_plugin_cache(package, tools, tool_root, products, log=log)
    summary["prunedPlugins"] = pruned
    summary["manualSteps"] = _manual_steps(products, pruned)
    emit_phase(log, "write_manifest", path=str(base / MANIFEST_NAME))
    return summary


def update(
    request: InstallRequest, *, log: Callable[..., None] | None = None
) -> dict[str, Any]:
    """从发布包重刷已装工具并更新归属清单（基地不落盘代码）。

    Args:
        request: 与 install 相同的入参；``tools`` 留空即沿用归属清单里的工具。
        log: 阶段日志回调；为空时不打点（G-1）。

    Returns:
        install 摘要加上 ``mode="update"`` 与 ``previousVersion``（上一版版本号）。

    Raises:
        Blocked: 基地未安装、从基地自身运行、源包不完整、归属冲突（未加 force）。
        DecisionRequired: 清单未记录工具（异常状态，需人工指定 ``--tools``）。
        OSError: 读写失败（已按快照回退后重新抛出）。
    """
    package = Path(request.package).resolve()
    base = Path(request.base).resolve() if request.base else base_dir()
    _require_independent_package(package, base)
    previous = load_manifest(base)
    # 兼容读取：新清单只登记 assembly，旧清单可能只有 files，任一存在即视为已安装。
    if not previous.get("assembly") and not previous.get("files"):
        raise Blocked("missing_installation_manifest: " + str(base))
    summary = install(request, log=log)
    summary["mode"] = "update"
    summary["previousVersion"] = previous.get("version")
    return summary


def uninstall(request: UninstallRequest) -> dict[str, Any]:
    """按归属清单卸载成品，保留人工改动、备份、日志、.venv 与业务资料。

    Args:
        request: 卸载入参（见 ``UninstallRequest``）。

    Returns:
        ``{base, scope, tools, full, agents[], skills[], files[], fileCounts,
        agentCounts, skillCounts, removed, remaining, venv, logsKept, hint, dryRun}``；
        ``agents`` / ``skills`` 的 ``status`` 为 ``remove`` / ``preserve`` / ``missing``。
        基地只存状态，``files`` 恒为空清单；全量卸载保留 ``.venv`` 与 ``logs/``，并在
        ``hint`` 中提示重装可直接复用。``dry_run=True`` 同样含 ``venv`` / ``logsKept`` /
        ``hint``，只缺真实删除才产生的 ``removed`` / ``remaining``。

    Raises:
        Blocked: 范围非法、清单缺失、维护标记残留、工具未安装或成品路径越界。
        OSError: 删除或写清单失败。
    """
    if request.scope not in UNINSTALL_SCOPES:
        raise Blocked("invalid_uninstall_scope: " + str(request.scope))
    if request.scope == PARTIAL_UNINSTALL and not request.tools:
        raise Blocked("partial_uninstall_requires_tools")
    base = Path(request.base).resolve() if request.base else base_dir()
    tool_root = Path(request.tool_root).resolve() if request.tool_root else tool_home()
    _require_no_maintenance(base)
    manifest = load_manifest(base)
    # 兼容读取：新清单只登记 assembly，旧清单可能只有 files，任一存在即视为已安装。
    if not manifest.get("assembly") and not manifest.get("files"):
        raise Blocked("missing_installation_manifest: " + str(base))
    installed_tools: list[str] = list(manifest.get("assembly") or {})
    for tool in (manifest.get("skillsAssembly") or {}):
        if tool == CANONICAL_SKILLS_KEY:
            continue  # 保留键不是工具
        if tool not in installed_tools:
            installed_tools.append(tool)
    tools = _selected_tools_for_uninstall(request.tools, installed_tools)
    full = request.scope == UNSCOPED_UNINSTALL and not request.tools
    agents = _agent_uninstall_plan(manifest, tools, tool_root)
    skills = _skill_uninstall_plan(manifest, tools, tool_root)
    summary: dict[str, Any] = {
        "base": str(base),
        "scope": request.scope,
        "tools": tools,
        "full": full,
        "agents": agents,
        "skills": skills,
        # 基地不再持有发布包代码副本，基地文件清单恒为空（旧副本由用户手工清理）。
        "files": [],
        "fileCounts": _status_counts([]),
        "agentCounts": _status_counts(agents),
        "skillCounts": _status_counts(skills),
        "dryRun": request.dry_run,
    }
    # 保留项与提示先于 dry-run 早退赋值：调用方需在预览阶段就看到这些关键语义。
    summary["venv"] = {"path": str(base / VENV_DIR_NAME), "removed": False}
    summary["logsKept"] = True
    if full:
        summary["hint"] = FULL_UNINSTALL_HINT
    if request.dry_run:
        return summary
    summary["removed"] = _apply_uninstall(base, agents + skills)
    canonical_removed = _cleanup_unreferenced_canonical(manifest, tools, tool_root)
    summary["removed"]["canonical"] = canonical_removed
    summary["remaining"] = _update_manifest_after_uninstall(base, manifest, tools)
    return summary


def rollback(request: RollbackRequest) -> dict[str, Any]:
    """从基地内的备份快照恢复安装现场。

    Args:
        request: 回退入参（见 ``RollbackRequest``）。

    Returns:
        ``{backup, restore[], remove[], dryRun}``；``restore`` / ``remove`` 为
        ``<root>:<相对路径>`` 形式，``remove`` 表示快照里原本不存在、需要删除的条目。

    Raises:
        Blocked: 备份不在基地 backups 下、快照损坏、写盘后再有并发改动、
            恢复后哈希校验失败、维护标记指向别的备份。
        OSError: 读写失败。
    """
    base = Path(request.base).resolve() if request.base else base_dir()
    backup = Path(request.backup).resolve()
    backups_root = (base / BACKUPS_DIR_NAME).resolve()
    if not backup.is_relative_to(backups_root) or not backup.is_dir():
        raise Blocked("backup_outside_installation: " + str(backup))
    document = _load_snapshot(backup)
    roots = {name: Path(path) for name, path in document["roots"].items()}
    entries: list[dict[str, Any]] = list(document["entries"])
    marker = base / MAINTENANCE_NAME
    interrupted = _interrupted_backup(marker)
    if interrupted is not None and interrupted != backup:
        raise Blocked("wrong_recovery_backup: " + str(interrupted))
    _verify_backup_files(backup, entries)
    if interrupted is None:
        _verify_post_state(backup, roots)
    summary: dict[str, Any] = {
        "backup": str(backup),
        "restore": [_label(entry) for entry in entries if entry.get("sha") is not None],
        "remove": [
            _label(entry) for entry in entries if _absent_at_restore(entry, roots)
        ],
        "dryRun": request.dry_run,
    }
    if request.dry_run:
        return summary
    save(marker, {"backup": str(backup)})
    try:
        _restore(backup)
        _verify_restored(base)
        marker.unlink(missing_ok=True)
    except (OSError, Blocked) as error:  # 补偿事务兜底写盘/校验失败，回滚后保留异常链
        marker.unlink(missing_ok=True)
        raise error from error
    return summary


def _validate_package(package: Path) -> str:
    """校验发布包结构完整。

    Args:
        package: 发布包根目录。

    Returns:
        包内 ``VERSION`` 的文本（已去空白）。

    Raises:
        Blocked: 目录、VERSION、四类数据目录、header-spec 或实现入口缺失。
    """
    if not package.is_dir():
        raise Blocked("invalid_package: " + str(package))
    version_file = package / VERSION_NAME
    if not version_file.is_file():
        raise Blocked("incomplete_package: " + VERSION_NAME)
    version = version_file.read_text(encoding="utf-8-sig").strip()
    if not version:
        raise Blocked("invalid_package_version")
    for name, path in (
        (AGENTS_DIR_NAME, package / AGENTS_DIR_NAME),
        (ADAPTERS_DIR_NAME, package / ADAPTERS_DIR_NAME),
        (TEMPLATES_DIR_NAME, package / TEMPLATES_DIR_NAME),
        (SCRIPTS_DIR_NAME, package / SCRIPTS_DIR_NAME),
    ):
        if not path.is_dir():
            raise Blocked("incomplete_package: " + name)
    skills_root = package / SKILLS_DIR_NAME
    if skills_root.is_dir():
        for skill_dir in skills_root.iterdir():
            if skill_dir.is_dir() and not (
                skill_dir / assemble.SKILL_ENTRY_NAME
            ).is_file():
                raise Blocked(
                    "incomplete_package: " + SKILLS_DIR_NAME + "/" + skill_dir.name
                )
    header_spec = package / AGENTS_DIR_NAME / HEADER_SPEC_NAME
    if not header_spec.is_file():
        raise Blocked("incomplete_package: " + AGENTS_DIR_NAME + "/" + HEADER_SPEC_NAME)
    scripts = package / SCRIPTS_DIR_NAME
    if not (scripts / HARNESS_MODULE).is_file():
        raise Blocked("incomplete_package: " + SCRIPTS_DIR_NAME + "/" + HARNESS_MODULE)
    if not adapters.available_tools(package / ADAPTERS_DIR_NAME):
        raise Blocked("incomplete_package: " + ADAPTERS_DIR_NAME)
    return version


def _select_tools(
    tools: Sequence[str], manifest: dict[str, Any], adapters_root: Path
) -> list[str]:
    """确定本次要安装的工具。

    Args:
        tools: 显式指定的工具名；为空时沿用基地清单。
        manifest: 已有归属清单（可为空字典）。
        adapters_root: 发布包内的 adapters 目录。

    Returns:
        去重保序的工具名列表。

    Raises:
        DecisionRequired: 既未显式指定、基地也无记录（无 TTY 不猜，交人工决定）。
        Blocked: 工具名不在发布包内。
    """
    available = adapters.available_tools(adapters_root)
    selected = [tool for tool in tools if tool]
    if not selected:
        selected = list(manifest.get("tools") or [])
    if not selected:
        raise DecisionRequired(
            "select_tool_required: " + ", ".join(available),
            data={
                "kind": "tools",
                "choices": list(available),
                "prompt": "请选择目标工具，并确认目标 agent",
                "multi": True,
            },
        )
    unknown = [tool for tool in selected if tool not in available]
    if unknown:
        raise Blocked("unknown_tool: " + ",".join(unknown))
    return list(dict.fromkeys(selected))


def _assembly_products(
    package: Path,
    tools: Sequence[str],
    tool_root: Path,
    *,
    agents: Sequence[str] | None = None,
) -> list[dict[str, Any]]:
    """按工具组装指定（或全部）agent 成品（不写盘）。

    Args:
        package: 发布包根目录。
        tools: 目标工具名。
        tool_root: 工具发现目录的用户根（测试注入临时目录）。
        agents: ``--agent`` 匹配词；为空时组装 header-spec 声明的全部 agent。

    Returns:
        ``assemble.assemble_all`` 的成品清单（顺序为工具 × header-spec 声明顺序）。

    Raises:
        Blocked: manifest 或 header-spec 非法、agent 名未知或有歧义、正文缺失。
    """
    spec_path = package / AGENTS_DIR_NAME / HEADER_SPEC_NAME
    header_spec = adapters.load_header_spec(spec_path)
    selected = adapters.match_agents(adapters.declared_agents(header_spec), agents)
    products: list[dict[str, Any]] = []
    for tool in tools:
        manifest = adapters.load_manifest(tool, package / ADAPTERS_DIR_NAME)
        products.extend(
            assemble.assemble_all(
                manifest,
                header_spec,
                package / AGENTS_DIR_NAME,
                tool_root,
                agents=selected,
            )
        )
        marketplace = assemble.assemble_manual_marketplace(
            manifest, header_spec, products, tool_root
        )
        if marketplace is not None:
            products.append(marketplace)
    return products


def _canonical_skills_root(package: Path, tool_root: Path) -> Path:
    """解析 canonical skill 根目录（数据驱动：取 mode:canonical 的 manifest 声明）。

    Args:
        package: 发布包根目录。
        tool_root: 工具发现目录的用户根。

    Returns:
        canonical skill 根目录；无 canonical 工具时回退到标准 ``~/.agents/skills``。
    """
    for name in adapters.available_tools(package / ADAPTERS_DIR_NAME):
        manifest = adapters.load_manifest(name, package / ADAPTERS_DIR_NAME)
        if (
            adapters.skill_supported(manifest)
            and adapters.skill_discovery_mode(manifest) == assemble.CANONICAL_KIND
        ):
            return adapters.skill_discovery_dir(manifest, "user", tool_root)
    return tool_root / ".agents" / "skills"


def _skill_products(
    package: Path, tools: Sequence[str], tool_root: Path
) -> tuple[list[dict[str, Any]], list[dict[str, str]]]:
    """按工具组装全部 skill 的 canonical/link 落地计划（不写盘）。

    canonical 目录由 harness 落地一次（登记在 canonical 模式工具名下），link 模式
    工具在其发现目录建链接指向 canonical。canonical 始终先于 link 出现在产品列表。

    Args:
        package: 发布包根目录。
        tools: 目标工具名。
        tool_root: 工具发现目录的用户根（测试注入临时目录）。

    Returns:
        ``(products, skipped)``；``products`` 为 skill 成品清单，``skipped`` 为
        ``[{tool, reason, detail}]``，不支持 skill 的工具记 ``reason="unsupported"``。

    Raises:
        Blocked: manifest 非法或 skill 目录结构非法。
    """
    products: list[dict[str, Any]] = []
    skipped: list[dict[str, str]] = []
    skills_root = package / SKILLS_DIR_NAME
    canonical_root = _canonical_skills_root(package, tool_root)
    # canonical 始终由 harness 落地一次（即使本轮未选中 canonical 工具），否则 link 悬空。
    for name in adapters.available_tools(package / ADAPTERS_DIR_NAME):
        manifest = adapters.load_manifest(name, package / ADAPTERS_DIR_NAME)
        if (
            adapters.skill_supported(manifest)
            and adapters.skill_discovery_mode(manifest) == assemble.CANONICAL_KIND
        ):
            products.extend(
                assemble.assemble_skills(manifest, skills_root, tool_root, canonical_root)
            )
            break
    for tool in tools:
        manifest = adapters.load_manifest(tool, package / ADAPTERS_DIR_NAME)
        if not adapters.skill_supported(manifest):
            declared = manifest.get("skill_discovery") or {}
            skipped.append(
                {
                    "tool": tool,
                    "reason": "unsupported",
                    "detail": str(declared.get("reason") or ""),
                }
            )
            continue
        if adapters.skill_discovery_mode(manifest) == assemble.CANONICAL_KIND:
            continue  # canonical 已落地，避免重复登记到同一工具名下
        products.extend(
            assemble.assemble_skills(manifest, skills_root, tool_root, canonical_root)
        )
    return products, skipped


def _build_plan(
    old: dict[str, Any],
    products: list[dict[str, Any]],
    skill_products: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """计算本次安装的成品写盘计划与冲突清单（只读，不落盘）。

    基地只存状态，不再落盘发布包代码副本，因此计划里没有基地文件项。

    Args:
        old: 已有归属清单。
        products: 待写 agent 成品清单。
        skill_products: 待写 skill 成品清单。

    Returns:
        ``{"products", "skillProducts", "conflicts"}``：前两项均为 ``[{product, changed}]``，
        ``conflicts`` 为 ``[{scope, path, reason}]``。
    """
    conflicts: list[dict[str, str]] = []
    planned = _plan_products(old, products, conflicts)
    planned_skills = _plan_skill_products(old, skill_products or [], conflicts)
    return {
        "products": planned,
        "skillProducts": planned_skills,
        "conflicts": conflicts,
    }


def _plan_products(
    old: dict[str, Any], products: list[dict[str, Any]], conflicts: list[dict[str, str]]
) -> list[dict[str, Any]]:
    """标记每个成品是否需要重写，并把冲突登记进冲突清单。

    Args:
        old: 已有归属清单。
        products: 待写成品清单。
        conflicts: 冲突清单（原地追加）。

    Returns:
        ``[{product, changed}]``。
    """
    previous = old.get("assembly") or {}
    planned: list[dict[str, Any]] = []
    for product in products:
        path = Path(product["path"])
        checksum = sha(str(product["content"]).encode("utf-8"))
        registered = (previous.get(product["tool"]) or {}).get(product["agent"])
        current = sha(path.read_bytes()) if path.is_file() else None
        if product.get("shared"):
            # 共享文件读现有+合并生成，与内容不一致即重写；不做哈希归属冲突判定。
            planned.append({"product": product, "changed": current != checksum})
            continue
        if current == checksum:
            planned.append({"product": product, "changed": False})
            continue
        # 成品仍与旧归属清单哈希一致（未被人工改动）时，内容变化属于版本升级，
        # 正常覆盖；与旧清单不符才判为人工改动冲突需 --force。
        if registered and current == registered.get("hash"):
            planned.append({"product": product, "changed": True})
            continue
        if path.exists():
            reason = CONFLICT_MANAGED if registered else CONFLICT_UNOWNED
            conflicts.append({"scope": ROOT_TOOL, "path": str(path), "reason": reason})
        planned.append({"product": product, "changed": True})
    return planned


def _orphan_skill_safe_to_take_over(
    path: Path, checksum: str, *, allow_shell_rebuild: bool
) -> bool:
    """判断"无归属"残留 skill 目录能否安全接管（不违反"不静默覆盖人工改动"）。

    - 目录内容摘要与发布源完全一致 → True（本产品旧副本/迁移残留，字节一致无用户数据）；
    - canonical 位置缺 SKILL.md（损坏空壳、非有效 skill，harness 为 SSOT）→ True；
    - 其余（有 SKILL.md 但内容被改、或 link 位置非标准残留）→ False，保留报冲突。

    Args:
        path: 残留目录路径。
        checksum: 发布源目录摘要。
        allow_shell_rebuild: canonical 产品为 True，允许重建无 SKILL.md 的损坏空壳。

    Returns:
        可安全接管返回 True。
    """
    if not path.is_dir() or is_link(path):
        return False
    if dir_hash(path) == checksum:
        return True
    if allow_shell_rebuild and not (path / assemble.SKILL_ENTRY_NAME).is_file():
        return True
    return False


def _plan_skill_products(
    old: dict[str, Any], products: list[dict[str, Any]], conflicts: list[dict[str, str]]
) -> list[dict[str, Any]]:
    """标记每个 skill 目录成品是否需要重写，并把冲突登记进冲突清单。

    目录成品按目录摘要比对，存在性判断用 ``is_dir`` / ``exists`` 而非单文件的 ``is_file``。

    Args:
        old: 已有归属清单（读 ``skillsAssembly``）。
        products: 待写 skill 成品清单。
        conflicts: 冲突清单（原地追加）。

    Returns:
        ``[{product, changed}]``。
    """
    previous = old.get("skillsAssembly") or {}
    planned: list[dict[str, Any]] = []
    for product in products:
        path = Path(product["path"])
        checksum = product["hash"]
        registered = (previous.get(product["tool"]) or {}).get(product["skill"])
        if product.get("kind") == assemble.LINK_KIND:
            target = product.get("linkTo")
            linked = is_link(path) and (
                target is None or str(path.resolve()) == str(Path(target).resolve())
            )
            if linked:
                planned.append({"product": product, "changed": False})
                continue
            # 迁移：旧副本 hash 与归属清单一致 → 允许替换为 link；否则视为人工改动。
            if path.exists() and not is_link(path):
                current = dir_hash(path) if path.is_dir() else None
                if registered and current == registered.get("hash"):
                    planned.append({"product": product, "changed": True})
                    continue
                # 无归属残留且与发布源字节一致 → 安全接管（写盘时移除旧副本再建链）
                if not registered and _orphan_skill_safe_to_take_over(
                    path, checksum, allow_shell_rebuild=False
                ):
                    product["adopt"] = True
                    planned.append({"product": product, "changed": True})
                    continue
                reason = CONFLICT_MANAGED if registered else CONFLICT_UNOWNED
                conflicts.append({"scope": ROOT_TOOL, "path": str(path), "reason": reason})
            planned.append({"product": product, "changed": True})
            continue
        current = dir_hash(path) if path.is_dir() and not is_link(path) else None
        if current == checksum:
            planned.append({"product": product, "changed": False})
            continue
        if registered and current == registered.get("hash"):
            planned.append({"product": product, "changed": True})
            continue
        if not registered and path.exists() and _orphan_skill_safe_to_take_over(
            path, checksum, allow_shell_rebuild=True
        ):
            # canonical 由 harness 管理：损坏空壳/一致旧副本可从发布源安全重建
            planned.append({"product": product, "changed": True})
            continue
        if path.exists():
            reason = CONFLICT_MANAGED if registered else CONFLICT_UNOWNED
            conflicts.append({"scope": ROOT_TOOL, "path": str(path), "reason": reason})
        planned.append({"product": product, "changed": True})
    return planned


def _conflict_message(conflicts: list[dict[str, str]]) -> str:
    """把冲突清单拼成单行阻断原因。

    Args:
        conflicts: 冲突清单。

    Returns:
        ``"<原因>: <路径>, ...（人工改动默认不覆盖，确认后加 --force）"``。
    """
    reasons = sorted({item["reason"] for item in conflicts})
    paths = [item["path"] for item in conflicts]
    return (
        "; ".join(reasons)
        + ": "
        + ", ".join(paths)
        + "（人工改动默认不覆盖，确认后加 --force 重跑）"
    )


def _owned_tools(tools: Sequence[str], manifest: dict[str, Any]) -> list[str]:
    """合并本次工具与旧归属清单已登记的工具。

    子集安装只改写选中成品，旧清单里的其它工具仍属受管范围，必须继续登记，
    否则卸载只按清单删除会留下孤儿文件。

    Args:
        tools: 本次目标工具。
        manifest: 已有归属清单。

    Returns:
        去重保序的工具名列表：旧清单登记的工具在前，本次新增的工具追加在后。
    """
    # 以旧清单顺序为基准（否则交替子集安装会让 tools 顺序翻转 → 反复写盘、反复备份），
    # 新增工具追加在末尾。
    previous = [str(tool) for tool in (manifest.get("assembly") or {})]
    return list(dict.fromkeys([*previous, *map(str, tools)]))


def _is_unchanged(
    old: dict[str, Any],
    plan: dict[str, Any],
    tools: Sequence[str],
    version: str,
) -> bool:
    """判断本次安装是否会改变磁盘状态（幂等判定）。

    归属清单只登记状态（``version`` / ``tools`` / ``assembly``）：清单存在、版本与
    工具一致、且成品与本次发布包一致即视为已装；基地不再持有代码副本，因此没有
    基地文件需要比对。

    Args:
        old: 已有归属清单。
        plan: 写盘计划。
        tools: 合并后的有效工具集（``_owned_tools`` 口径，避免子集安装反复写盘）。
        version: 本次发布包版本（只改版本不重刷会导致 update 漏记新版本）。

    Returns:
        为真表示清单已存在且版本、工具、成品都与本次发布包一致。
    """
    if not old.get("assembly"):
        return False
    if old.get("version") != version:
        return False
    if list(tools) != list(old.get("tools") or []):
        return False
    if any(item["changed"] for item in (plan.get("skillProducts") or [])):
        return False
    return not any(item["changed"] for item in plan["products"])


def file_counts(files: dict[str, Any]) -> dict[str, int]:
    """统计分节文件清单的计数，供摘要默认呈现而无需展开文件明细。

    Args:
        files: ``{分节名: 文件列表}`` 形式的清单。

    Returns:
        ``{分节名: 条目数}``；列表为 None 时按 0 计。
    """
    return {key: len(values or []) for key, values in files.items()}


def _status_counts(items: list[dict[str, str]]) -> dict[str, int]:
    """按 ``status`` 统计卸载计划条目数，供默认摘要呈现。

    Args:
        items: 含 ``status`` 键的卸载计划条目。

    Returns:
        ``{remove: N, preserve: N, missing: N}``（固定三键，便于渲染层稳定读取）。
    """
    return {
        status: sum(1 for item in items if item.get("status") == status)
        for status in ("remove", "preserve", "missing")
    }


def _manual_steps(
    products: list[dict[str, Any]], pruned: Sequence[dict[str, str]] | None = None
) -> list[str]:
    """汇总 manual 插件的手动启用提示（不写用户级 settings.json）。

    Args:
        products: 本轮全部成品（含 manual 插件产品）。
        pruned: 本轮清理的旧插件缓存条目。

    Returns:
        去重后的提示列表；存在 manual 插件时追加缓存刷新提示，清理过旧缓存时
        追加重启提示。
    """
    steps: list[str] = []
    for product in products:
        hint = str(product.get("enabledHint") or "")
        if not hint:
            continue
        step = "在 ~/.codebuddy/settings.json 启用 " + hint
        if step not in steps:
            steps.append(step)
    if steps:
        steps.append(MANUAL_CACHE_REFRESH_HINT)
    if pruned:
        steps.append(MANUAL_RESTART_HINT)
    return steps


def _summary(
    version: str,
    tools: Sequence[str],
    base: Path,
    plan: dict[str, Any],
    products: list[dict[str, Any]],
    skills_skipped: Sequence[dict[str, str]] | None = None,
) -> dict[str, Any]:
    """构造安装摘要（dry-run 与真实执行的公共部分）。

    Args:
        version: 发布包版本。
        tools: 本次目标工具。
        base: 基地目录。
        plan: 写盘计划。
        products: agent 成品清单（用于汇总降级报告）。
        skills_skipped: 不支持 skill 而被跳过的工具报告。

    Returns:
        摘要字典。
    """
    downgrades: list[dict[str, Any]] = []
    for product in products:
        for note in product.get("downgrades") or []:
            downgrades.append(
                {
                    "tool": product["tool"],
                    "agent": product["agent"],
                    "field": note.get("field"),
                    "from": note.get("from"),
                    "to": note.get("to"),
                    "reason": note.get("reason"),
                }
            )
    files = {
        "write": [],
        "unchanged": [],
        "remove": [],
        "preserve": [],
    }
    return {
        "version": version,
        "tools": list(tools),
        "base": str(base),
        "files": files,
        "fileCounts": file_counts(files),
        "agents": [
            {
                "tool": item["product"]["tool"],
                "agent": item["product"]["agent"],
                "path": str(item["product"]["path"]),
                "changed": item["changed"],
            }
            for item in plan["products"]
        ],
        "skills": [
            {
                "tool": item["product"]["tool"],
                "skill": item["product"]["skill"],
                "path": str(item["product"]["path"]),
                "changed": item["changed"],
            }
            for item in (plan.get("skillProducts") or [])
        ],
        "skillsSkipped": [dict(item) for item in (skills_skipped or [])],
        "manualSteps": _manual_steps(products),
        "prunedPlugins": [],
        "downgrades": downgrades,
        "conflicts": list(plan["conflicts"]),
    }


def _prune_stale_plugin_cache(
    package: Path,
    tools: Sequence[str],
    tool_root: Path,
    products: list[dict[str, Any]],
    *,
    log: Callable[..., None] | None = None,
) -> list[dict[str, str]]:
    """清理本工具 dualRegister 插件中与当前版本不一致的 CodeBuddy 插件缓存。

    只处理 manifest 声明了 ``plugin_cache`` 的工具，且只删本轮组装产出的
    manual 插件名对应的旧版本目录与注册表条目；其它插件（含 CodeBuddy 自建
    agent）一律不碰。注册表读不出或结构异常时整体跳过，不阻断安装。

    Args:
        package: 发布包根目录。
        tools: 本轮目标工具。
        tool_root: 工具发现目录的用户根。
        products: 本轮全部成品（用于取 manual 插件的当前版本）。
        log: 阶段日志回调；为空时不打点。

    Returns:
        已清理条目列表，每项含 ``plugin`` / ``marketplace`` / ``version`` / ``path``。
    """
    pruned: list[dict[str, str]] = []
    for tool in tools:
        manifest = adapters.load_manifest(tool, package / ADAPTERS_DIR_NAME)
        cache_dir = adapters.manual_plugin_cache_dir(manifest, tool_root)
        registry = adapters.manual_plugin_registry_file(manifest, tool_root)
        if cache_dir is None or registry is None:
            continue
        marketplace = str(
            (manifest.get("manual_agents") or {}).get("marketplace", {}).get("name")
            or ""
        )
        current = {
            str(product["manualAgent"]): _manifest_version(product["content"])
            for product in products
            if product.get("manualAgent")
            and product.get("tool") == tool
            and product.get("kind") == "manual-plugin-manifest"
        }
        if not current:
            continue
        pruned.extend(
            _prune_plugin_cache_for_tool(cache_dir, registry, marketplace, current)
        )
    if pruned:
        emit_phase(log, "prune_plugin_cache", status=f"pruned:{len(pruned)}")
    return pruned


def _manifest_version(content: str) -> str:
    """从 plugin.json 成品正文取 version；解析失败时返回空串（视为无需清理）。"""
    try:
        payload = json.loads(content)
    except json.JSONDecodeError:
        return ""
    value = payload.get("version") if isinstance(payload, dict) else None
    return str(value) if value is not None else ""


def _prune_plugin_cache_for_tool(
    cache_dir: Path,
    registry: Path,
    marketplace: str,
    current: dict[str, str],
) -> list[dict[str, str]]:
    """对单个工具执行缓存清理：删旧版本目录，并从注册表移除指向已失效目录的条目。"""
    pruned: list[dict[str, str]] = []
    for plugin, version in current.items():
        if not version:
            continue
        pruned.extend(
            _prune_plugin_versions(cache_dir, plugin, version, marketplace)
        )
    if pruned:
        _prune_plugin_registry(registry)
    return pruned


def _read_plugin_registry(registry: Path) -> dict[str, Any] | None:
    """读取已安装插件注册表；缺失、不可读或结构异常时返回 None。"""
    try:
        data = json.loads(registry.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None
    if not isinstance(data, dict) or not isinstance(data.get("plugins"), dict):
        return None
    return data


def _prune_plugin_versions(
    cache_dir: Path,
    plugin: str,
    current_version: str,
    marketplace: str,
) -> list[dict[str, str]]:
    """删除某插件在 marketplace 缓存下与当前版本不一致的旧版本目录。"""
    pruned: list[dict[str, str]] = []
    plugin_dir = cache_dir / marketplace / plugin
    try:
        stale = [
            entry
            for entry in plugin_dir.iterdir()
            if entry.is_dir() and entry.name != current_version
        ]
    except OSError:
        return pruned
    for entry in stale:
        try:
            shutil.rmtree(entry)
        except OSError as error:
            raise Blocked(
                "prune_plugin_cache_failed: " + str(entry) + ": " + str(error)
            ) from error
        pruned.append(
            {
                "plugin": plugin,
                "marketplace": marketplace,
                "version": entry.name,
                "path": str(entry),
            }
        )
    return pruned


def _prune_plugin_registry(registry: Path) -> None:
    """移除注册表中 ``installPath`` 已不存在的条目（目录被清理后必然失效）。"""
    data = _read_plugin_registry(registry)
    if data is None:
        return
    changed = False
    for key in list(data["plugins"]):
        entries = data["plugins"][key]
        if not isinstance(entries, list):
            continue
        kept = [
            entry
            for entry in entries
            if not (
                isinstance(entry, dict)
                and not Path(str(entry.get("installPath") or "")).exists()
            )
        ]
        if len(kept) != len(entries):
            changed = True
            if kept:
                data["plugins"][key] = kept
            else:
                del data["plugins"][key]
    if changed:
        try:
            save(registry, data)
        except OSError as error:
            raise Blocked(
                "prune_plugin_registry_failed: " + str(registry) + ": " + str(error)
            ) from error


def _commit(
    base: Path,
    tool_root: Path,
    version: str,
    products: list[dict[str, Any]],
    tools: Sequence[str],
    plan: dict[str, Any],
    *,
    previous: dict[str, Any] | None = None,
    skill_products: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    """执行写盘：备份 → 维护标记 → 写成品种/清单 → 自校验。

    Args:
        base: 基地目录。
        tool_root: 工具发现目录的用户根。
        version: 发布包版本。
        products: agent 成品清单。
        tools: 合并后的有效工具集（写进归属清单的 ``tools``）。
        plan: 写盘计划。
        previous: 已有归属清单；用于继承本次未参与组装的成品登记。
        skill_products: skill 目录成品清单（本次组装的全部 skill）。

    Returns:
        ``{"backup": <备份路径>, "written": [], "removed": []}``；基地不再落盘
        代码副本，两个清单恒为空（保留键以稳定摘要结构）。

    Raises:
        Blocked: 写后哈希校验失败（已回退）。
        OSError: 读写失败（已回退）。
    """
    roots = {ROOT_BASE: base, ROOT_TOOL: tool_root}
    entries = _snapshot_entries(base, tool_root, plan)
    backup = _backup(base, roots, entries)
    save(base / MAINTENANCE_NAME, {"backup": str(backup), "version": version})
    try:
        changed = [item["product"] for item in plan["products"] if item["changed"]]
        changed_skills = [
            item["product"]
            for item in (plan.get("skillProducts") or [])
            if item["changed"]
        ]
        assemble.write_products(changed)
        assemble.write_skills(changed_skills)
        manifest = _manifest_document(
            version,
            tools,
            products,
            previous=previous,
            skill_products=skill_products or [],
        )
        save(base / MANIFEST_NAME, manifest)
        # 只校验本次写盘的成品：继承项可能带人工改动（由 doctor 报 manifest_hash_mismatch），
        # 不应让子集安装因无关文件阻断，否则 --force 也无法解除。
        _verify(
            base,
            _manifest_document(version, tools, changed, skill_products=changed_skills),
        )
        save(backup / "post.json", _post_snapshot(roots, entries))
        (base / MAINTENANCE_NAME).unlink(missing_ok=True)
        return {"backup": str(backup), "written": [], "removed": []}
    except (OSError, Blocked) as error:  # 补偿事务兜底写盘/校验失败，回滚后保留异常链
        _restore(backup)
        (base / MAINTENANCE_NAME).unlink(missing_ok=True)
        raise error from error


def _manifest_document(
    version: str,
    tools: Sequence[str],
    products: list[dict[str, Any]],
    *,
    previous: dict[str, Any] | None = None,
    skill_products: Sequence[dict[str, Any]] = (),
) -> dict[str, Any]:
    """构造归属清单内容（只存状态字段）。

    Args:
        version: 发布包版本。
        tools: 合并后的有效工具集。
        products: 本次组装的 agent 成品清单。
        previous: 已有归属清单；其 ``assembly`` / ``skillsAssembly`` 里本次未参与组装的
            成品原样继承。
        skill_products: 本次组装的 skill 目录成品清单。

    Returns:
        ``{version, tools, assembly, skillsAssembly?, installedAt}``；不记录基地代码副本与
        源包路径。``skillsAssembly`` 仅在本次有 skill 或旧清单已有该段时写入。
    """
    # 继承旧清单里本次未参与组装的成品：子集安装只改写选中项，不放弃其它受管文件。
    assembly: dict[str, dict[str, Any]] = {
        str(tool): dict(agents or {})
        for tool, agents in ((previous or {}).get("assembly") or {}).items()
    }
    skills_assembly: dict[str, dict[str, Any]] = {
        str(tool): dict(skills or {})
        for tool, skills in ((previous or {}).get("skillsAssembly") or {}).items()
    }
    for product in products:
        if product.get("shared"):
            continue  # 共享文件不登记哈希归属，卸载不接管、doctor 不比对
        assembly.setdefault(str(product["tool"]), {})[str(product["agent"])] = {
            "path": str(product["path"]),
            "hash": sha(str(product["content"]).encode("utf-8")),
        }
    for product in skill_products:
        entry = {
            "path": str(product["path"]),
            "hash": str(product["hash"]),
            "kind": product.get("kind", assemble.CANONICAL_KIND),
        }
        if product.get("linkTo"):
            entry["linkTo"] = str(product["linkTo"])
        skills_assembly.setdefault(str(product["tool"]), {})[str(product["skill"])] = entry
    document: dict[str, Any] = {
        "version": version,
        "tools": list(tools),
        "assembly": assembly,
        "installedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
    }
    if skill_products or (previous or {}).get("skillsAssembly"):
        canonical = (previous or {}).get("skillsAssembly", {}).get(CANONICAL_SKILLS_KEY)
        for product in skill_products:
            if product.get("canonical"):
                canonical = {"path": str(Path(product["canonical"]).parent)}
                break
        if canonical:
            skills_assembly[CANONICAL_SKILLS_KEY] = canonical
        document["skillsAssembly"] = skills_assembly
    return document


def _verify(base: Path, manifest: dict[str, Any]) -> None:
    """写后自校验：给定归属清单记录的每个文件都必须与哈希一致。

    Args:
        base: 基地目录。
        manifest: 只含本次写盘成品的归属清单（调用方不传继承项）。

    Raises:
        Blocked: 任一文件缺失或哈希不一致（消息以 ``post_install_hash_mismatch`` 开头）。
    """
    try:
        check_owned(base, manifest)
    except Blocked as error:
        raise Blocked("post_install_hash_mismatch: " + str(error)) from error


def _snapshot_entries(
    base: Path, tool_root: Path, plan: dict[str, Any]
) -> list[dict[str, Any]]:
    """生成备份快照条目（记录写盘前的哈希，缺失为 None）。

    Args:
        base: 基地目录。
        tool_root: 工具发现目录的用户根。
        plan: 写盘计划。

    Returns:
        ``[{root, rel, sha}]``；基地侧只含归属清单自身，其余为成品；``rel`` 相对
        各自根目录。

    Raises:
        Blocked: 成品路径不在工具发现根目录内（避免快照落到越界位置）。
    """
    entries: list[dict[str, Any]] = []
    for rel in SNAPSHOT_BASE_FILES:
        target = base / rel
        entries.append(
            {"root": ROOT_BASE, "rel": rel, "sha": _file_sha(target)}
        )
    for item in plan["products"]:
        path = Path(item["product"]["path"])
        try:
            rel = path.relative_to(tool_root).as_posix()
        except ValueError as error:
            raise Blocked("assembly_path_outside_tool_home: " + str(path)) from error
        entries.append({"root": ROOT_TOOL, "rel": rel, "sha": _file_sha(path)})
    for item in plan.get("skillProducts") or []:
        product = item["product"]
        target_dir = Path(product["path"])
        source_dir = Path(product["source"])
        try:
            rel_dir = target_dir.relative_to(tool_root)
        except ValueError as error:
            raise Blocked(
                "assembly_path_outside_tool_home: " + str(target_dir)
            ) from error
        if product.get("kind") == assemble.LINK_KIND:
            # link 只记元数据（sha=None），绝不 rglob 跟随进 canonical 造成重复字节。
            # 记录写盘前的存在状态与旧指向，供 rollback 精确还原。
            existed = is_link(target_dir)
            prior = (
                str(target_dir.resolve()) if existed and target_dir.exists() else None
            )
            entries.append(
                {
                    "root": ROOT_TOOL,
                    "rel": rel_dir.as_posix(),
                    "sha": None,
                    "link": True,
                    "linkTo": str(product.get("linkTo")),
                    "existedBefore": existed,
                    "priorLinkTo": prior,
                }
            )
            continue
        relatives: set[str] = set()
        if source_dir.is_dir():
            relatives.update(
                path.relative_to(source_dir).as_posix()
                for path in source_dir.rglob("*")
                if path.is_file()
            )
        if target_dir.is_dir():
            relatives.update(
                path.relative_to(target_dir).as_posix()
                for path in target_dir.rglob("*")
                if path.is_file()
            )
        for relative in sorted(relatives):
            entries.append(
                {
                    "root": ROOT_TOOL,
                    "rel": (rel_dir / relative).as_posix(),
                    "sha": _file_sha(target_dir / relative),
                }
            )
    return entries


def _roots_document(roots: dict[str, Path]) -> dict[str, str]:
    """把快照根目录渲染成可 JSON 序列化的映射。

    Args:
        roots: ``{根标识: 目录}``。

    Returns:
        ``{根标识: 绝对路径文本}``。
    """
    return {name: str(path) for name, path in roots.items()}


def _post_snapshot(
    roots: dict[str, Path], entries: list[dict[str, Any]]
) -> dict[str, Any]:
    """生成写盘后的快照（供 rollback 做并发变化校验）。

    Args:
        roots: 两个快照根目录。
        entries: 写盘前的快照条目。

    Returns:
        ``{roots, entries}``，条目中的 ``sha`` 替换为写盘后的实际哈希。
    """
    after: list[dict[str, Any]] = []
    for entry in entries:
        if entry.get("link"):
            # link 条目不按文件哈希比对，原样保留元数据（并发校验另在 _restore 处理）。
            after.append(dict(entry))
            continue
        target = roots[entry["root"]] / entry["rel"]
        after.append({**entry, "sha": _file_sha(target)})
    return {"roots": _roots_document(roots), "entries": after}


def _backup(
    base: Path, roots: dict[str, Path], entries: list[dict[str, Any]]
) -> Path:
    """把写盘前存在的文件复制到备份目录。

    Args:
        base: 基地目录。
        roots: 两个快照根目录。
        entries: 快照条目。

    Returns:
        备份目录 ``<基地>/backups/<纳秒时间戳>``。

    Raises:
        OSError: 备份写入失败。
    """
    backup = base / BACKUPS_DIR_NAME / str(time.time_ns())
    for entry in entries:
        if entry["sha"] is None:
            continue
        source = roots[entry["root"]] / entry["rel"]
        save(backup / "files" / entry["root"] / entry["rel"], source.read_bytes())
    save(
        backup / "snapshot.json",
        {"roots": _roots_document(roots), "entries": entries},
    )
    return backup


def _restore(backup: Path) -> None:
    """按备份快照回滚（供安装失败与后续 rollback 复用）。

    Args:
        backup: 备份目录。

    Raises:
        Blocked: 备份内容哈希与快照不一致（拒绝用损坏备份覆盖现场）。
        OSError: 恢复写入失败。
    """
    document = json.loads((Path(backup) / "snapshot.json").read_text(encoding="utf-8"))
    roots = {name: Path(path) for name, path in document["roots"].items()}
    for entry in document["entries"]:
        if entry.get("link"):
            # link 不走 safe()（其拒绝 symlink），直接按根目录拼路径并校验边界。
            root = roots[entry["root"]].resolve()
            target = root / entry["rel"]
            if not target.resolve().is_relative_to(root) and not is_link(target):
                raise Blocked("unsafe_path: " + entry["rel"])
            if is_link(target):
                remove_link(target)
            if entry.get("existedBefore") and entry.get("priorLinkTo"):
                create_link(target, Path(entry["priorLinkTo"]))
            continue
        target = safe(roots[entry["root"]], entry["rel"])
        if entry["sha"] is None:
            if target.is_file():
                target.unlink()
            continue
        source = Path(backup) / "files" / entry["root"] / entry["rel"]
        content = source.read_bytes()
        if sha(content) != entry["sha"]:
            raise Blocked("corrupt_backup: " + entry["rel"])
        save(target, content)


def _require_no_maintenance(base: Path) -> None:
    """检查维护标记，避免在未完成的安装上叠加写入。

    Args:
        base: 基地目录。

    Raises:
        Blocked: 维护标记存在，提示先处理上次中断的安装。
    """
    marker = base / MAINTENANCE_NAME
    if marker.exists():
        raise Blocked("maintenance_recovery_required: " + str(marker))


def _file_sha(path: Path) -> str | None:
    """计算文件哈希。

    Args:
        path: 文件路径。

    Returns:
        文件存在时为 SHA-256，否则为 ``None``（快照用它表示“原本不存在”）。
    """
    return sha(path.read_bytes()) if path.is_file() else None


def _require_independent_package(package: Path, base: Path) -> None:
    """确认 update 不是从基地自身运行。

    Args:
        package: 本次作为源的发布包根目录。
        base: 基地目录。

    Raises:
        Blocked: 当前模块或发布包位于基地内（基地会被本次写入覆盖，不能自己更新自己）。
    """
    origin = Path(__file__).resolve()
    if origin.is_relative_to(base) or package.is_relative_to(base):
        raise Blocked("update_requires_independent_release_package: " + str(package))


def _selected_tools_for_uninstall(
    requested: Sequence[str], installed: Sequence[str]
) -> list[str]:
    """确定本次卸载的工具范围。

    Args:
        requested: 显式指定的工具名；为空表示全部已装工具。
        installed: 归属清单记录的工具名。

    Returns:
        去重保序的工具名列表。

    Raises:
        Blocked: 指定了未安装的工具名。
    """
    selected = [tool for tool in requested if tool]
    if not selected:
        return list(installed)
    unknown = [tool for tool in selected if tool not in installed]
    if unknown:
        raise Blocked("tool_not_installed: " + ",".join(unknown))
    return list(dict.fromkeys(selected))


def _disposal_status(
    path: Path,
    checksum: Any,
    *,
    is_dir: bool = False,
    link_entry: bool = False,
    link_to: Any = None,
) -> str:
    """判定单个受管成品的处置方式（文件按哈希，目录按摘要，link 按指向）。

    Args:
        path: 成品路径。
        checksum: 归属清单记录的哈希或目录摘要。
        is_dir: 为真时按目录口径比对（skill 目录）。
        link_entry: 为真时按 link 口径判定（指向 canonical 才可删）。
        link_to: link 期望指向的 canonical 路径。

    Returns:
        ``missing``（已不存在）、``remove``（可删）或 ``preserve``（人工改动，保留）。
    """
    if link_entry:
        if not (path.exists() or is_link(path)):
            return "missing"
        ok = not link_to or str(path.resolve()) == str(Path(link_to).resolve())
        return "remove" if ok else "preserve"
    if is_dir:
        if not path.is_dir() or is_link(path):
            return "missing"
        return "remove" if dir_hash(path) == checksum else "preserve"
    if not path.is_file():
        return "missing"
    return "remove" if sha(path.read_bytes()) == checksum else "preserve"


def _agent_uninstall_plan(
    manifest: dict[str, Any], tools: Sequence[str], tool_root: Path
) -> list[dict[str, str]]:
    """生成成品（工具发现目录）的卸载计划。

    Args:
        manifest: 归属清单。
        tools: 本次卸载的工具名。
        tool_root: 工具发现目录的用户根（全路径必须落在此根内）。

    Returns:
        ``[{tool, agent, path, status}]``。

    Raises:
        Blocked: 成品路径不是绝对路径或不在工具发现根内（拒绝删除基地外的文件）。
    """
    plan: list[dict[str, str]] = []
    assembly = manifest.get("assembly") or {}
    for tool in tools:
        for agent, info in (assembly.get(tool) or {}).items():
            path = Path(str(info.get("path")))
            # 与 hash_issues 的兜底口径区分：卸载会真删文件，相对路径无法确定落点，
            # 因此单独报专用原因码，而不是含糊的「路径越界」。
            if not path.is_absolute():
                raise Blocked("assembly_path_not_absolute: " + str(path))
            if not path.resolve().is_relative_to(tool_root):
                raise Blocked("assembly_path_outside_tool_home: " + str(path))
            plan.append(
                {
                    "tool": tool,
                    "agent": agent,
                    "path": str(path),
                    "status": _disposal_status(path, info.get("hash")),
                }
            )
    return plan


def _canonical_in_use(
    manifest: dict[str, Any], uninstalling: Sequence[str], canonical_path: str
) -> bool:
    """判断某 canonical 目录是否仍被"未卸载的工具"引用。

    canonical 只在最后一个引用它的工具卸载后才可删除；link 工具的 ``linkTo``
    与 canonical 工具自身的 ``path`` 都算引用。

    Args:
        manifest: 归属清单。
        uninstalling: 本次卸载的工具名。
        canonical_path: canonical 目录绝对路径文本。

    Returns:
        仍有其它工具引用返回 True。
    """
    leaving = set(uninstalling)
    for tool, skills in (manifest.get("skillsAssembly") or {}).items():
        if tool == CANONICAL_SKILLS_KEY or tool in leaving:
            continue
        for info in (skills or {}).values():
            if str(info.get("path")) == canonical_path:
                return True
            if str(info.get("linkTo") or "") == canonical_path:
                return True
    return False


def _skill_uninstall_plan(
    manifest: dict[str, Any], tools: Sequence[str], tool_root: Path
) -> list[dict[str, str]]:
    """生成 skill 目录成品的卸载计划。

    Args:
        manifest: 归属清单。
        tools: 本次卸载的工具名。
        tool_root: 工具发现目录的用户根（全路径必须落在此根内）。

    Returns:
        ``[{tool, skill, path, status, kind, kindOf, linkTo?}]``；``kindOf`` 为
        ``canonical`` / ``link``（旧清单缺省按 canonical）。

    Raises:
        Blocked: 成品路径不是绝对路径或不在工具发现根内。
    """
    plan: list[dict[str, str]] = []
    skills_assembly = manifest.get("skillsAssembly") or {}
    for tool in tools:
        for skill, info in (skills_assembly.get(tool) or {}).items():
            path = Path(str(info.get("path")))
            # 与 hash_issues 的兜底口径区分：卸载会真删目录，相对路径无法确定落点，
            # 因此单独报专用原因码，而不是含糊的「路径越界」。
            if not path.is_absolute():
                raise Blocked("assembly_path_not_absolute: " + str(path))
            # link 本身位于工具发现目录内，但 resolve() 会跳到 canonical；
            # 对 link 用未解析路径判定越界，canonical 用解析后路径。
            kind = info.get("kind")  # None = 旧格式（工具目录下整目录复制的真实副本）
            is_link_entry = kind == assemble.LINK_KIND
            is_canonical_entry = kind == assemble.CANONICAL_KIND
            containment = path if is_link_entry else path.resolve()
            if not containment.is_relative_to(tool_root):
                raise Blocked("assembly_path_outside_tool_home: " + str(path))
            status = _disposal_status(
                path,
                info.get("hash"),
                is_dir=not is_link_entry,
                link_entry=is_link_entry,
                link_to=info.get("linkTo"),
            )
            if is_canonical_entry:
                # 只有"明确标记 canonical"的条目才延迟到 _cleanup_unreferenced_canonical 清理。
                # 旧格式（kind 缺失）是工具目录下的真实副本，必须按摘要正常删除，
                # 否则卸载后残留成孤儿目录，导致下次 install 报 unowned_conflict。
                status = "preserve"
            item = {
                "tool": tool,
                "skill": skill,
                "path": str(path),
                "kind": "skill",
                "kindOf": kind or assemble.CANONICAL_KIND,
                "status": status,
            }
            if info.get("linkTo"):
                item["linkTo"] = str(info["linkTo"])
            plan.append(item)
    return plan


def _apply_uninstall(
    base: Path, items: list[dict[str, str]]
) -> dict[str, list[str]]:
    """执行删除，只删哈希/摘要一致的成品。

    Args:
        base: 基地目录。
        items: agent 与 skill 成品卸载计划的拼接。

    Returns:
        ``{"agents": [工具/agent], "skills": [工具/skill], "files": []}``；基地不再持有
        代码副本，``files`` 恒为空清单。
    """
    removed: dict[str, list[str]] = {"agents": [], "skills": [], "files": []}
    for item in items:
        if item["status"] != "remove":
            continue
        path = Path(item["path"])
        if item.get("kind") == "skill":
            # 绝不 rmtree link：Windows Junction 的 rmtree 可能穿透到 canonical 目标。
            if item.get("kindOf") == assemble.LINK_KIND or is_link(path):
                remove_link(path)
            else:
                shutil.rmtree(path, ignore_errors=True)
            removed["skills"].append(item["tool"] + "/" + item["skill"])
        else:
            path.unlink(missing_ok=True)
            removed["agents"].append(item["tool"] + "/" + item["agent"])
    _prune_empty_dirs(base)
    return removed


def _cleanup_unreferenced_canonical(
    manifest: dict[str, Any], uninstalling: Sequence[str], tool_root: Path
) -> list[str]:
    """卸载后清理"不再被任何工具引用"的 harness 管理 canonical 目录。

    只删除归属清单里登记过的 skill 名（不碰 ~/.agents/skills 里 openspec 等其它
    skill），且仅当该 canonical 目录 hash 与清单一致（未人工改动）才删。

    Args:
        manifest: 卸载前归属清单（含未卸载工具的 skill 登记）。
        uninstalling: 本次卸载的工具名。
        tool_root: 工具发现目录用户根。

    Returns:
        已删除的 canonical skill 名列表。
    """
    skills_assembly = manifest.get("skillsAssembly") or {}
    canonical_info = skills_assembly.get(CANONICAL_SKILLS_KEY) or {}
    canonical_root = canonical_info.get("path")
    if not canonical_root:
        return []
    canonical_base = Path(str(canonical_root))
    # 收集清单登记过的所有 canonical skill 路径与摘要。
    candidates: dict[str, Any] = {}
    for tool, skills in skills_assembly.items():
        if tool == CANONICAL_SKILLS_KEY:
            continue
        for skill, info in (skills or {}).items():
            if info.get("kind") == assemble.CANONICAL_KIND:
                candidates[str(info.get("path"))] = info.get("hash")
    removed: list[str] = []
    for candidate, checksum in candidates.items():
        if _canonical_in_use(manifest, uninstalling, candidate):
            continue
        path = Path(candidate)
        if not path.is_dir() or is_link(path):
            continue
        if not path.resolve().is_relative_to(tool_root):
            continue
        if dir_hash(path) != checksum:
            continue  # 人工改动，保留
        shutil.rmtree(path, ignore_errors=True)
        removed.append(path.name)
    return removed


def _prune_empty_dirs(base: Path) -> None:
    """删除基地内因卸载而变空的目录，保留 .venv、备份与日志目录。

    Args:
        base: 基地目录。
    """
    if not base.is_dir():
        return
    directories = [path for path in base.rglob("*") if path.is_dir()]
    for path in sorted(directories, key=lambda item: len(item.parts), reverse=True):
        if path == base or PRESERVED_DIR_NAMES & set(path.parts):
            continue
        if not any(path.iterdir()):
            path.rmdir()


def _update_manifest_after_uninstall(
    base: Path,
    manifest: dict[str, Any],
    tools: Sequence[str],
) -> dict[str, Any]:
    """卸载后重写归属清单；不再有成品时移除清单。

    Args:
        base: 基地目录。
        manifest: 卸载前的归属清单。
        tools: 本次卸载的工具名。

    Returns:
        ``{tools, files, manifest}``；``manifest`` 为 ``None`` 表示清单已整体移除，
        ``files`` 恒为空清单（基地代码副本不在归属范围内）。
    """
    assembly = dict(manifest.get("assembly") or {})
    skills_assembly = dict(manifest.get("skillsAssembly") or {})
    for tool in tools:
        assembly.pop(tool, None)
        skills_assembly.pop(tool, None)
    # 保留键不是工具：当没有任何工具再登记 skill 时，一并移除 _canonical。
    if not any(key != CANONICAL_SKILLS_KEY for key in skills_assembly):
        skills_assembly.pop(CANONICAL_SKILLS_KEY, None)
    remaining_tools = [
        tool for tool in (manifest.get("tools") or []) if tool not in tools
    ]
    if not assembly and not skills_assembly:
        (base / MANIFEST_NAME).unlink(missing_ok=True)
        if base.is_dir() and not any(base.iterdir()):
            base.rmdir()
        return {"tools": [], "files": [], "manifest": None}
    # 旧清单的 files 段读取时忽略，写回时不再生成（只写 assembly 四键）。
    document = {
        key: value
        for key, value in manifest.items()
        if key in ("version", "installedAt")
    }
    remaining_document: dict[str, Any] = {
        "tools": remaining_tools,
        "assembly": assembly,
    }
    if skills_assembly:
        remaining_document["skillsAssembly"] = skills_assembly
    document.update(remaining_document)
    save(base / MANIFEST_NAME, document)
    return {
        "tools": remaining_tools,
        "files": [],
        "manifest": str(base / MANIFEST_NAME),
    }


def _load_snapshot(backup: Path) -> dict[str, Any]:
    """读取并校验备份快照结构。

    Args:
        backup: 备份目录。

    Returns:
        含 ``roots`` 与 ``entries`` 的快照文档。

    Raises:
        Blocked: 快照缺失、无法解析或结构不完整（不做猜测性修复）。
        OSError: 快照不可读。
    """
    path = backup / "snapshot.json"
    if not path.is_file():
        raise Blocked("damaged_backup: " + str(backup))
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise Blocked("damaged_backup: " + str(backup)) from error
    if not isinstance(document, dict):
        raise Blocked("damaged_backup: " + str(backup))
    if not document.get("roots") or not isinstance(document.get("entries"), list):
        raise Blocked("damaged_backup: " + str(backup))
    return document


def _interrupted_backup(marker: Path) -> Path | None:
    """读取维护标记里记录的备份路径。

    Args:
        marker: 维护标记文件。

    Returns:
        标记存在时为其指向的备份目录；不存在时为 ``None``。

    Raises:
        Blocked: 标记无法解析或未记录备份路径（提示人工处理上次中断的操作）。
        OSError: 标记不可读。
    """
    if not marker.is_file():
        return None
    try:
        document = json.loads(marker.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise Blocked("damaged_maintenance_marker: " + str(marker)) from error
    recorded = document.get("backup") if isinstance(document, dict) else None
    if not recorded:
        raise Blocked("damaged_maintenance_marker: " + str(marker))
    return Path(str(recorded)).resolve()


def _verify_backup_files(backup: Path, entries: list[dict[str, Any]]) -> None:
    """校验备份内容与快照记录的哈希一致。

    Args:
        backup: 备份目录。
        entries: 快照条目。

    Raises:
        Blocked: 备份文件缺失或哈希不一致（拒绝用损坏备份覆盖现场）。
    """
    for entry in entries:
        if entry.get("sha") is None:
            continue
        source = backup / "files" / entry["root"] / entry["rel"]
        if not source.is_file() or sha(source.read_bytes()) != entry["sha"]:
            raise Blocked("corrupt_backup: " + str(entry["rel"]))


def _verify_post_state(backup: Path, roots: dict[str, Path]) -> None:
    """校验当前磁盘状态仍等于备份时记录的“写盘后状态”。

    Args:
        backup: 备份目录。
        roots: 快照根目录映射。

    Raises:
        Blocked: 写盘之后又有并发改动（此时回退会吞掉别人的修改）。
        OSError: 快照不可读。
    """
    path = backup / "post.json"
    if not path.is_file():
        return
    try:
        document = json.loads(path.read_text(encoding="utf-8"))
    except json.JSONDecodeError as error:
        raise Blocked("damaged_backup: " + str(backup)) from error
    for entry in document.get("entries") or []:
        target = roots[entry["root"]] / entry["rel"]
        if _file_sha(target) != entry.get("sha"):
            raise Blocked("rollback_concurrent_change: " + str(entry["rel"]))


def _verify_restored(base: Path) -> None:
    """回退后按归属清单复核哈希。

    Args:
        base: 基地目录。

    Raises:
        Blocked: 恢复后的文件与清单不一致（消息以 ``rollback_hash_mismatch`` 开头）。
    """
    manifest = load_manifest(base)
    if not manifest:
        return
    try:
        check_owned(base, manifest)
    except Blocked as error:
        raise Blocked("rollback_hash_mismatch: " + str(error)) from error


def _label(entry: dict[str, Any]) -> str:
    """把快照条目渲染成 ``<root>:<相对路径>`` 形式。

    Args:
        entry: 快照条目。

    Returns:
        报告用的条目标识。
    """
    return str(entry["root"]) + ":" + str(entry["rel"])


def _absent_at_restore(entry: dict[str, Any], roots: dict[str, Path]) -> bool:
    """判断快照里原本不存在的条目此刻是否仍占位（回退时需要删除）。

    Args:
        entry: 快照条目。
        roots: 快照根目录映射。

    Returns:
        快照记录的哈希为 ``None`` 且当前文件存在时为真。
    """
    if entry.get("sha") is not None:
        return False
    return (roots[entry["root"]] / entry["rel"]).exists()
