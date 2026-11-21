"""安装命令族：把发布包三层落盘（源包 → 用户级基地 → 工具发现目录）并维护归属清单。

调用：``harness.py`` 的 ``install`` / ``update`` / ``uninstall`` / ``rollback`` 分派；
      ``doctor`` 复用 ``hash_issues`` 做归属一致性检查。
输入：发布包根目录（``VERSION`` / ``agents`` / ``adapters`` / ``templates`` / ``scripts``）、
      目标工具清单、``ZMCPZ_HARNESS_HOME``（用户级根，语义等价于用户主目录，未设时取
      ``Path.home()``）、``ZMCPZ_HARNESS_TOOL_HOME``（工具发现目录的用户根，未设时同上）。
输出：``install()`` → 安装摘要（版本 / 工具 / 基地 / 文件清单 / 成品清单 / 降级 / 冲突 /
      备份路径 / 是否 dry-run）；``update()`` → 同 install 并附 ``mode=update``；
      ``uninstall()`` → 删除与保留清单；``rollback()`` → 恢复与删除清单。
副作用：写基地、写工具发现目录、写备份与归属清单；``dry_run=True`` 只回计划清单不落盘。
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
import stat
import time
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any, Sequence

import adapters
import assemble
from common import Blocked, DecisionRequired, safe, save, sha

BASE_DIR_NAME = ".zmcpz-harness"
VENV_DIR_NAME = ".venv"
MANIFEST_NAME = "manifest.json"
MAINTENANCE_NAME = "MAINTENANCE"
BACKUPS_DIR_NAME = "backups"
LOGS_DIR_NAME = "logs"
VERSION_NAME = "VERSION"
AGENTS_DIR_NAME = "agents"
ADAPTERS_DIR_NAME = "adapters"
TEMPLATES_DIR_NAME = "templates"
SCRIPTS_DIR_NAME = "scripts"
HEADER_SPEC_NAME = "header-spec.yaml"
HARNESS_MODULE = "harness.py"

HOME_ENV = "ZMCPZ_HARNESS_HOME"
TOOL_HOME_ENV = "ZMCPZ_HARNESS_TOOL_HOME"

# 基地需要复制的发布包目录；config/ 属项目级（init 播种），不进基地。
PACKAGE_DIRS = (
    AGENTS_DIR_NAME,
    ADAPTERS_DIR_NAME,
    TEMPLATES_DIR_NAME,
    SCRIPTS_DIR_NAME,
)
# 这些目录/后缀即便出现在发布包内也不落盘：缓存与旧版内嵌依赖（已改由 .venv 承载）。
SKIPPED_DIR_NAMES = frozenset({"__pycache__", "_vendor"})
SKIPPED_SUFFIXES = frozenset({".pyc", ".pyo"})

# 备份快照的两个根：基地与工具发现目录的用户根。
ROOT_BASE = "base"
ROOT_TOOL = "tool"
# 全量卸载保留的目录（可追溯日志与手工回退快照）。
PRESERVED_DIR_NAMES = frozenset({BACKUPS_DIR_NAME, LOGS_DIR_NAME})
FULL_UNINSTALL_HINT = "如需再用请重新 install"
WRITABLE_MODE = stat.S_IREAD | stat.S_IWRITE | stat.S_IEXEC
UNSCOPED_UNINSTALL = "full"
PARTIAL_UNINSTALL = "partial"
UNINSTALL_SCOPES = (UNSCOPED_UNINSTALL, PARTIAL_UNINSTALL)
# 基地内不参与归属哈希的文件：manifest.json 自引用（其余机相关配置已移除）。
UNTRACKED_BASE_FILES = (MANIFEST_NAME,)

CONFLICT_MANAGED = "managed_conflict"
CONFLICT_UNOWNED = "unowned_conflict"


@dataclass(frozen=True)
class InstallRequest:
    """install 的入参。

    Attributes:
        package: 发布包根目录（须含 VERSION / agents / adapters / templates / scripts）。
        tools: 目标工具名；为空时沿用基地归属清单里的工具，仍为空则要求人工显式指定。
        agents: 目标 agent 名或前缀；为空时组装 header-spec 声明的全部 agent。
        force: 覆盖人工改动过的受管文件与他人同名文件。
        dry_run: 只输出计划清单，不写任何文件（含备份）。
        base: 基地目录（``~/.zmcpz-harness`` 本身）；为空时按环境变量解析。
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
        scope: ``full`` 卸载全部工具并清理 .venv；``partial`` 仅卸载 ``tools``。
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
        用户级根的绝对路径：优先显式值，其次 ``ZMCPZ_HARNESS_HOME``，最后 ``Path.home()``。
    """
    if explicit is not None:
        return Path(explicit).resolve()
    override = os.environ.get(HOME_ENV)
    return Path(override).resolve() if override else Path.home().resolve()


def base_dir() -> Path:
    """返回用户级基地目录。

    Returns:
        ``<用户级根>/.zmcpz-harness`` 的绝对路径（未创建）。
    """
    return user_root() / BASE_DIR_NAME


def tool_home() -> Path:
    """返回工具发现目录的用户根。

    Returns:
        优先 ``ZMCPZ_HARNESS_TOOL_HOME``，否则与基地使用同一用户级根，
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

    Args:
        base: 基地目录。
        manifest: 归属清单（含 ``files`` 与 ``assembly``）。

    Returns:
        ``[{scope, path, label, reason}]``：
        ``scope`` 为 ``base`` / ``tool``，``path`` 为基地相对路径或成品绝对路径，
        ``label`` 用于拼阻断消息（基地文件为相对路径、成品为 ``工具/agent``），
        ``reason`` 恒为 ``managed_conflict``（口径与 install 冲突报告一致）。
    """
    issues: list[dict[str, str]] = []
    root = Path(base)
    for rel, checksum in (manifest.get("files") or {}).items():
        target = safe(root, rel)
        if not target.is_file() or sha(target.read_bytes()) != checksum:
            issues.append(
                {
                    "scope": ROOT_BASE,
                    "path": rel,
                    "label": rel,
                    "reason": CONFLICT_MANAGED,
                }
            )
    for tool, agents in (manifest.get("assembly") or {}).items():
        for agent, info in (agents or {}).items():
            path = Path(str(info.get("path")))
            if not path.is_file() or sha(path.read_bytes()) != info.get("hash"):
                issues.append(
                    {
                        "scope": ROOT_TOOL,
                        "path": str(path),
                        "label": tool + "/" + agent,
                        "reason": CONFLICT_MANAGED,
                    }
                )
    return issues


def check_owned(base: Path | str, manifest: dict[str, Any]) -> None:
    """校验归属清单记录的文件仍与哈希一致。

    Args:
        base: 基地目录。
        manifest: 归属清单（含 ``files`` 与 ``assembly``）。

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
    """执行安装：校验源包 → 选工具 → 基地落盘 → 组装成品 → 写归属清单。

    Args:
        request: 安装入参（见 ``InstallRequest``）。
        log: 阶段日志回调；为空时不打点（G-1）。

    Returns:
        安装摘要字典，含 ``version`` / ``tools`` / ``base`` / ``files`` / ``fileCounts`` /
        ``agents`` / ``downgrades`` / ``conflicts`` / ``backup`` / ``dryRun`` /
        ``unchanged``。``fileCounts`` 为分节计数，无需展开 ``files`` 即可呈现摘要。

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
    files = _package_files(package)
    products = _assembly_products(package, tools, tool_root, agents=request.agents)
    emit_phase(log, "assemble", path=str(package / AGENTS_DIR_NAME))
    plan = _build_plan(base, old, files, products)
    if plan["conflicts"] and not request.force and not request.dry_run:
        raise Blocked(_conflict_message(plan["conflicts"]))
    unchanged = _is_unchanged(old, plan, tools)
    summary = _summary(version, tools, base, plan, products)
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
            package,
            files,
            products,
            tools,
            plan,
        )
    )
    emit_phase(log, "write_manifest", path=str(base / MANIFEST_NAME))
    return summary


def update(
    request: InstallRequest, *, log: Callable[..., None] | None = None
) -> dict[str, Any]:
    """从发布包刷新基地，并按归属清单重刷已装工具。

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
    if not previous.get("files"):
        raise Blocked("missing_installation_manifest: " + str(base))
    summary = install(request, log=log)
    summary["mode"] = "update"
    summary["previousVersion"] = previous.get("version")
    return summary


def uninstall(request: UninstallRequest) -> dict[str, Any]:
    """按归属清单卸载受管文件，保留人工改动、备份、日志与业务资料。

    Args:
        request: 卸载入参（见 ``UninstallRequest``）。

    Returns:
        ``{base, scope, tools, full, agents[], files[], fileCounts, agentCounts,
        removed, remaining, venv, logsKept, hint, dryRun}``；``agents`` / ``files``
        的 ``status`` 为 ``remove`` / ``preserve`` / ``missing``。全量卸载会清理
        .venv 并在 ``hint`` 中提示重新安装，``logs/`` 始终保留。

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
    if not manifest.get("files") and not manifest.get("assembly"):
        raise Blocked("missing_installation_manifest: " + str(base))
    installed = list(manifest.get("assembly") or {})
    tools = _selected_tools_for_uninstall(request.tools, installed)
    full = request.scope == UNSCOPED_UNINSTALL and not request.tools
    agents = _agent_uninstall_plan(manifest, tools, tool_root)
    files = _base_uninstall_plan(base, manifest.get("files") or {}) if full else []
    summary: dict[str, Any] = {
        "base": str(base),
        "scope": request.scope,
        "tools": tools,
        "full": full,
        "agents": agents,
        "files": files,
        "fileCounts": _status_counts(files),
        "agentCounts": _status_counts(agents),
        "dryRun": request.dry_run,
    }
    if request.dry_run:
        return summary
    summary["removed"] = _apply_uninstall(base, agents, files)
    summary["remaining"] = _update_manifest_after_uninstall(
        base, manifest, tools, files, full
    )
    if full:
        summary["venv"] = _remove_venv(base)
        summary["logsKept"] = True
        summary["hint"] = FULL_UNINSTALL_HINT
    else:
        summary["venv"] = {"path": str(base / VENV_DIR_NAME), "removed": False}
        summary["logsKept"] = True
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


def _package_files(package: Path) -> dict[str, bytes]:
    """收集需要落到基地的发布包文件。

    Args:
        package: 发布包根目录。

    Returns:
        ``{基地相对路径(posix): 字节}``；不含缓存文件与 ``.pyc``。

    Raises:
        Blocked: 包内出现符号链接（避免把仓库外内容带进基地）。
        OSError: 文件不可读。
    """
    files: dict[str, bytes] = {}
    for name in PACKAGE_DIRS:
        for path in sorted((package / name).rglob("*")):
            if SKIPPED_DIR_NAMES & set(path.parts) or path.suffix in SKIPPED_SUFFIXES:
                continue
            if path.is_symlink():
                raise Blocked("package_symlink: " + str(path))
            if not path.is_file():
                continue
            files[path.relative_to(package).as_posix()] = path.read_bytes()
    files[VERSION_NAME] = (package / VERSION_NAME).read_bytes()
    return files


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
    return products


def _build_plan(
    base: Path,
    old: dict[str, Any],
    files: dict[str, bytes],
    products: list[dict[str, Any]],
) -> dict[str, Any]:
    """计算本次安装的写盘计划与冲突清单（只读，不落盘）。

    Args:
        base: 基地目录。
        old: 已有归属清单。
        files: 待落盘基地文件。
        products: 待写成品清单。

    Returns:
        ``{"files", "writes", "unchanged", "stale", "products", "conflicts"}``：
        ``writes`` 为 ``[{rel, data}]``，``stale`` 为 ``[{rel, owned}]``，
        ``products`` 为 ``[{product, changed}]``，``conflicts`` 为
        ``[{scope, path, reason}]``。
    """
    old_files = old.get("files") or {}
    writes: list[dict[str, Any]] = []
    unchanged: list[str] = []
    conflicts: list[dict[str, str]] = []
    for rel in sorted(files):
        data = files[rel]
        checksum = sha(data)
        target = base / rel
        if not target.exists():
            writes.append({"rel": rel, "data": data})
            continue
        current = sha(target.read_bytes()) if target.is_file() else None
        if current == checksum:
            unchanged.append(rel)
            continue
        # 受管文件仍与旧清单记录一致（未被人工改动）时，内容变化属于版本升级，
        # 正常覆盖即可；只有与旧清单不符（人工改过）才判冲突需 --force。
        if rel in old_files and current == old_files[rel]:
            writes.append({"rel": rel, "data": data})
            continue
        reason = CONFLICT_MANAGED if rel in old_files else CONFLICT_UNOWNED
        conflicts.append({"scope": ROOT_BASE, "path": rel, "reason": reason})
        writes.append({"rel": rel, "data": data})
    stale = _stale_entries(base, old_files, files)
    planned = _plan_products(old, products, conflicts)
    return {
        "files": list(files),
        "writes": writes,
        "unchanged": unchanged,
        "stale": stale,
        "products": planned,
        "conflicts": conflicts,
    }


def _stale_entries(
    base: Path, old_files: dict[str, str], files: dict[str, bytes]
) -> list[dict[str, Any]]:
    """找出归属清单里有、本次发布包已没有的文件。

    Args:
        base: 基地目录。
        old_files: 旧归属清单的文件哈希。
        files: 本次待落盘文件。

    Returns:
        ``[{rel, owned}]``；``owned`` 表示文件未被人工改动、可以安全删除。
    """
    stale: list[dict[str, Any]] = []
    for rel in sorted(old_files):
        if rel in files:
            continue
        target = base / rel
        owned = target.is_file() and sha(target.read_bytes()) == old_files[rel]
        stale.append({"rel": rel, "owned": owned})
    return stale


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


def _is_unchanged(
    old: dict[str, Any],
    plan: dict[str, Any],
    tools: Sequence[str],
) -> bool:
    """判断本次安装是否会改变磁盘状态（幂等判定）。

    Args:
        old: 已有归属清单。
        plan: 写盘计划。
        tools: 本次目标工具。

    Returns:
        为真表示基地与成品都与本次发布包一致。
    """
    if not old.get("files"):
        return False
    if list(tools) != list(old.get("tools") or []):
        return False
    if plan["writes"] or plan["stale"]:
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


def _summary(
    version: str,
    tools: Sequence[str],
    base: Path,
    plan: dict[str, Any],
    products: list[dict[str, Any]],
) -> dict[str, Any]:
    """构造安装摘要（dry-run 与真实执行的公共部分）。

    Args:
        version: 发布包版本。
        tools: 本次目标工具。
        base: 基地目录。
        plan: 写盘计划。
        products: 成品清单（用于汇总降级报告）。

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
        "write": [item["rel"] for item in plan["writes"]],
        "unchanged": list(plan["unchanged"]),
        "remove": [item["rel"] for item in plan["stale"] if item["owned"]],
        "preserve": [item["rel"] for item in plan["stale"] if not item["owned"]],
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
        "downgrades": downgrades,
        "conflicts": list(plan["conflicts"]),
    }


def _commit(
    base: Path,
    tool_root: Path,
    version: str,
    package: Path,
    files: dict[str, bytes],
    products: list[dict[str, Any]],
    tools: Sequence[str],
    plan: dict[str, Any],
) -> dict[str, Any]:
    """执行写盘：备份 → 维护标记 → 写文件/成品/清单 → 自校验。

    Args:
        base: 基地目录。
        tool_root: 工具发现目录的用户根。
        version: 发布包版本。
        package: 发布包根目录。
        files: 待落盘基地文件。
        products: 成品清单。
        tools: 本次目标工具。
        plan: 写盘计划。

    Returns:
        ``{"backup": <备份路径>, "written": [...], "removed": [...]}``。

    Raises:
        Blocked: 写后哈希校验失败（已回退）。
        OSError: 读写失败（已回退）。
    """
    roots = {ROOT_BASE: base, ROOT_TOOL: tool_root}
    entries = _snapshot_entries(base, tool_root, plan)
    backup = _backup(base, roots, entries)
    save(base / MAINTENANCE_NAME, {"backup": str(backup), "version": version})
    try:
        written = _write_files(base, plan)
        removed = _remove_stale(base, plan)
        changed = [item["product"] for item in plan["products"] if item["changed"]]
        assemble.write_products(changed)
        manifest = _manifest_document(version, tools, base, package, files, products)
        save(base / MANIFEST_NAME, manifest)
        _verify(base, manifest)
        save(backup / "post.json", _post_snapshot(roots, entries))
        (base / MAINTENANCE_NAME).unlink(missing_ok=True)
        return {"backup": str(backup), "written": written, "removed": removed}
    except (OSError, Blocked) as error:  # 补偿事务兜底写盘/校验失败，回滚后保留异常链
        _restore(backup)
        (base / MAINTENANCE_NAME).unlink(missing_ok=True)
        raise error from error


def _write_files(base: Path, plan: dict[str, Any]) -> list[str]:
    """写基地文件（未变的文件不重写）。

    Args:
        base: 基地目录。
        plan: 写盘计划。

    Returns:
        实际写入的相对路径清单。

    Raises:
        Blocked: 目标越界或为符号链接。
        OSError: 写入失败。
    """
    written: list[str] = []
    for item in plan["writes"]:
        save(safe(base, item["rel"]), item["data"])
        written.append(item["rel"])
    return written


def _remove_stale(base: Path, plan: dict[str, Any]) -> list[str]:
    """删除归属清单里已被发布包移除、且未被人工改动的文件。

    Args:
        base: 基地目录。
        plan: 写盘计划。

    Returns:
        已删除的相对路径清单；人工改动过的陈旧文件保留不动（不接管）。
    """
    removed: list[str] = []
    for item in plan["stale"]:
        if not item["owned"]:
            continue
        target = safe(base, item["rel"])
        if target.is_file():
            target.unlink()
            removed.append(item["rel"])
    return removed


def _manifest_document(
    version: str,
    tools: Sequence[str],
    base: Path,
    package: Path,
    files: dict[str, bytes],
    products: list[dict[str, Any]],
) -> dict[str, Any]:
    """构造归属清单内容。

    Args:
        version: 发布包版本。
        tools: 本次目标工具。
        base: 基地目录。
        package: 发布包根目录。
        files: 已落盘的基地文件。
        products: 成品清单。

    Returns:
        ``{version, tools, files, base, assembly}``。
    """
    assembly: dict[str, dict[str, Any]] = {}
    for product in products:
        assembly.setdefault(str(product["tool"]), {})[str(product["agent"])] = {
            "path": str(product["path"]),
            "hash": sha(str(product["content"]).encode("utf-8")),
        }
    return {
        "version": version,
        "tools": list(tools),
        "files": {rel: sha(data) for rel, data in sorted(files.items())},
        "base": {
            "home": str(base),
            "package": str(package),
            "installedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        },
        "assembly": assembly,
    }


def _verify(base: Path, manifest: dict[str, Any]) -> None:
    """写后自校验：归属清单记录的每个文件都必须与哈希一致。

    Args:
        base: 基地目录。
        manifest: 刚写入的归属清单。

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
        ``[{root, rel, sha}]``；``rel`` 相对各自根目录。

    Raises:
        Blocked: 成品路径不在工具发现根目录内（避免快照落到越界位置）。
    """
    entries: list[dict[str, Any]] = []
    base_rels = sorted(set(plan["files"]) | set(UNTRACKED_BASE_FILES))
    for rel in base_rels:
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


def _disposal_status(path: Path, checksum: Any) -> str:
    """判定单个受管文件的处置方式。

    Args:
        path: 文件路径。
        checksum: 归属清单记录的哈希。

    Returns:
        ``missing``（已不存在）、``remove``（哈希一致，可删）或 ``preserve``（人工改动，保留）。
    """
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
        Blocked: 成品路径不在工具发现根内（拒绝删除基地外的文件）。
    """
    plan: list[dict[str, str]] = []
    assembly = manifest.get("assembly") or {}
    for tool in tools:
        for agent, info in (assembly.get(tool) or {}).items():
            path = Path(str(info.get("path")))
            if not path.is_absolute() or not path.resolve().is_relative_to(tool_root):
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


def _base_uninstall_plan(base: Path, files: dict[str, Any]) -> list[dict[str, str]]:
    """生成基地受管文件的卸载计划。

    Args:
        base: 基地目录。
        files: 归属清单的 ``files`` 映射。

    Returns:
        ``[{rel, status}]``。

    Raises:
        Blocked: 相对路径越出基地（拒绝删除基地外的文件）。
    """
    plan: list[dict[str, str]] = []
    for rel, checksum in files.items():
        plan.append({"rel": rel, "status": _disposal_status(safe(base, rel), checksum)})
    return plan


def _apply_uninstall(
    base: Path, agents: list[dict[str, str]], files: list[dict[str, str]]
) -> dict[str, list[str]]:
    """执行删除，只删哈希一致的受管文件。

    Args:
        base: 基地目录。
        agents: 成品卸载计划。
        files: 基地文件卸载计划。

    Returns:
        ``{"agents": [工具/agent], "files": [基地相对路径]}``。
    """
    removed: dict[str, list[str]] = {"agents": [], "files": []}
    for item in agents:
        if item["status"] != "remove":
            continue
        Path(item["path"]).unlink(missing_ok=True)
        removed["agents"].append(item["tool"] + "/" + item["agent"])
    for item in files:
        if item["status"] != "remove":
            continue
        safe(base, item["rel"]).unlink(missing_ok=True)
        removed["files"].append(item["rel"])
    _prune_empty_dirs(base)
    return removed


def _remove_readonly(func: Any, path: str, _exc_info: Any) -> None:
    """为只读文件补写权限后重试删除。

    Args:
        func: ``shutil.rmtree`` 传入的删除回调。
        path: 删除失败的路径。
        _exc_info: 原始异常信息（仅用于签名兼容）。
    """
    os.chmod(path, WRITABLE_MODE)
    func(path)


def _remove_venv(base: Path) -> dict[str, Any]:
    """全量卸载时删除基地内的 .venv。

    Args:
        base: 基地目录。

    Returns:
        ``{path, removed}``；目录不存在时 ``removed`` 为 False。

    Raises:
        Blocked: .venv 是符号链接或不是目录。
        OSError: 删除失败。
    """
    target = base / VENV_DIR_NAME
    if not target.exists() and not target.is_symlink():
        return {"path": str(target), "removed": False}
    if target.is_symlink() or not target.is_dir():
        raise Blocked("unsafe_venv_path: " + str(target))
    shutil.rmtree(target, onerror=_remove_readonly)
    return {"path": str(target), "removed": True}


def _prune_empty_dirs(base: Path) -> None:
    """删除基地内因卸载而变空的目录，保留备份与日志目录。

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
    files: list[dict[str, str]],
    full: bool,
) -> dict[str, Any]:
    """卸载后重写归属清单；受管内容清空时移除清单与运行配置。

    Args:
        base: 基地目录。
        manifest: 卸载前的归属清单。
        tools: 本次卸载的工具名。
        files: 基地文件卸载计划。
        full: 是否为全量卸载（决定是否删除基地受管文件记录）。

    Returns:
        ``{tools, files, manifest}``；``manifest`` 为 ``None`` 表示清单已整体移除。
    """
    assembly = dict(manifest.get("assembly") or {})
    for tool in tools:
        assembly.pop(tool, None)
    remaining_files: dict[str, Any] = {}
    if not full:
        remaining_files = dict(manifest.get("files") or {})
    else:
        previous = manifest.get("files") or {}
        for item in files:
            if item["status"] == "preserve":
                remaining_files[item["rel"]] = previous.get(item["rel"])
    remaining_tools = [
        tool for tool in (manifest.get("tools") or []) if tool not in tools
    ]
    if not assembly and not remaining_files:
        (base / MANIFEST_NAME).unlink(missing_ok=True)
        if base.is_dir() and not any(base.iterdir()):
            base.rmdir()
        return {"tools": [], "files": [], "manifest": None}
    document = {
        **manifest,
        "tools": remaining_tools,
        "files": remaining_files,
        "assembly": assembly,
    }
    save(base / MANIFEST_NAME, document)
    return {
        "tools": remaining_tools,
        "files": sorted(remaining_files),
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
