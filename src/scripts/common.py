"""公共底层：为配置、安装与命令入口提供共享的异常、摘要与文件操作。

Blocked：已识别的阻断条件，由 harness.py 转为结构化结果，退出码 2。
DecisionRequired：需要人工决定的条件，由 harness.py 转为结构化结果，退出码 3。
sha(data)：对完整字节计算 SHA-256，不排除任何业务或流程字段。
dir_hash(root)：对目录内全部文件按相对路径排序后聚合 SHA-256，用于 skill 目录型成品。
save(path, data)：创建父目录并写入 bytes、UTF-8 文本或 JSON；会覆盖指定文件，
    不自行备份、不检测并发、不提供原子写入，调用者负责归属与冲突检查。
safe(root, relative)：解析并校验路径位于指定根目录内，拒绝越界路径与符号链接。
is_link / create_link / remove_link：跨平台链接助手，Windows 用 Junction、POSIX 用相对 symlink；
    Windows Junction 需查 reparse point 位（is_symlink() 对 Junction 返回 False）。

本模块无命令行入口，被其他脚本以短名导入（flat-import）；除 save 外不主动写文件。
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
from pathlib import Path


class Blocked(ValueError):
    """已识别的阻断条件，由上层转为结构化结果并返回退出码 2。

    Attributes:
        data: 可选的附加数据，由 harness 渲染进结果的 ``data`` 字段；
            例如 doctor 阻断时携带完整 ``issues`` 清单，默认空字典。
    """

    def __init__(self, reason: str, data: dict[str, object] | None = None) -> None:
        """保存阻断原因与可选附加数据。

        Args:
            reason: 阻断原因（同时作为 ``str(error)`` 与首要 reasonCode）。
            data: 附加的结构化数据；为 None 时视为空字典。
        """
        super().__init__(reason)
        self.data: dict[str, object] = data if data is not None else {}


class DecisionRequired(Exception):
    """需要人工决定的条件，由上层转为结构化结果并返回退出码 3。

    本类为本产品对 v1.13 公共底层的唯一扩展：设计约定「无 TTY 不猜」，
    需要用户在候选中拍板时以退出码 3 表达，而不是伪装成阻断或执行错误。

    Attributes:
        data: 可选的附加数据，例如 init 要求选模板时携带候选清单。
    """

    def __init__(self, reason: str, data: dict[str, object] | None = None) -> None:
        """保存决策原因与可选附加数据。

        Args:
            reason: 决策原因（同时作为 ``str(error)`` 与首要 reasonCode）。
            data: 附加的结构化数据；为 None 时视为空字典。
        """
        super().__init__(reason)
        self.data: dict[str, object] = data if data is not None else {}


def sha(data: bytes) -> str:
    """计算字节内容的 SHA-256 摘要。

    Args:
        data: 待摘要的完整字节内容。

    Returns:
        64 位小写十六进制摘要字符串。
    """
    return hashlib.sha256(data).hexdigest()


def save(path: Path | str, data: bytes | str | dict[str, object]) -> None:
    """写入文件，父目录缺失时自动创建。

    Args:
        path: 目标文件路径。
        data: bytes 原样写入；str 按 UTF-8 写入；dict 转为缩进 2 的 JSON 文本。

    文本一律按 UTF-8 字节写入、不做平台换行转换（LF 原样保留）：
    受管文件的哈希用于判定「是否被人工改动」，若按平台把 LF 转成 CRLF，
    同一份内容在不同系统上的哈希会不同，校验误判为冲突。

    Raises:
        OSError: 目录无法创建或文件无法写入。
    """
    target = Path(path)
    target.parent.mkdir(parents=True, exist_ok=True)
    if isinstance(data, bytes):
        target.write_bytes(data)
        return
    if isinstance(data, str):
        text = data
    else:
        text = json.dumps(data, ensure_ascii=False, indent=2) + "\n"
    target.write_bytes(text.encode("utf-8"))


def dir_hash(root: Path | str) -> str:
    """计算目录摘要：目录内所有文件按相对路径排序后聚合 SHA-256。

    用于 skill 目录型成品的归属登记与一致性校验；空目录与非目录返回空内容摘要，
    调用方须先用 ``is_dir()`` 判定存在性。

    Args:
        root: 目录路径。

    Returns:
        64 位小写十六进制摘要字符串。
    """
    base = Path(root)
    digest = hashlib.sha256()
    if base.is_dir():
        paths = [item for item in base.rglob("*") if item.is_file()]
        for item in sorted(paths, key=lambda path: path.relative_to(base).as_posix()):
            digest.update(item.relative_to(base).as_posix().encode("utf-8"))
            digest.update(item.read_bytes())
    return digest.hexdigest()


def safe(root: Path | str, relative: Path | str) -> Path:
    """解析相对路径并保证其位于指定根目录内。

    Args:
        root: 允许写入的根目录。
        relative: 相对根目录的路径。

    Returns:
        解析后的绝对路径（未创建文件）。

    Raises:
        Blocked: 目标越出根目录，或目标本身是符号链接。
    """
    root_path = Path(root).resolve()
    result = root_path / relative
    if not result.resolve().is_relative_to(root_path) or result.is_symlink():
        raise Blocked("unsafe_path: " + str(relative))
    return result


# Windows FILE_ATTRIBUTE_REPARSE_POINT：Junction / symlink 均置位。
REPARSE_POINT = 0x400


def is_link(path: Path | str) -> bool:
    """判断路径是否为符号链接或 Windows Junction（不跟随目标）。

    ``Path.is_symlink()`` 对 Windows Junction 返回 False，故在 Windows 上
    另查 ``lstat().st_file_attributes`` 的 reparse point 位。

    Args:
        path: 待判定路径。

    Returns:
        是链接（symlink / Junction）返回 True，否则 False。
    """
    target = Path(path)
    if target.is_symlink():
        return True
    if os.name == "nt":
        try:
            return bool(target.lstat().st_file_attributes & REPARSE_POINT)
        except (OSError, AttributeError):
            return False
    return False


def create_link(link: Path | str, target: Path | str) -> None:
    """创建指向 canonical 的链接：Windows Junction / POSIX 相对 symlink。

    Args:
        link: 要创建的链接路径（其父目录会被创建）。
        target: 链接指向的目标目录（canonical）。

    Raises:
        OSError: 创建链接失败（如目标不存在、权限不足）。
    """
    link_path = Path(link)
    target_path = Path(target)
    link_path.parent.mkdir(parents=True, exist_ok=True)
    if os.name == "nt":
        # mklink 输出走系统本地编码（如中文 Windows 的 GBK）；必须按字节捕获，
        # 不可 text=True——否则 subprocess 读取线程按 UTF-8 解码会抛 UnicodeDecodeError。
        subprocess.run(
            ["cmd", "/c", "mklink", "/J", str(link_path), str(target_path)],
            check=True,
            capture_output=True,
        )
    else:
        link_path.symlink_to(
            os.path.relpath(target_path, link_path.parent), target_is_directory=True
        )


def remove_link(path: Path | str) -> None:
    """只删链接本身，绝不跟随/删除目标内容。

    非链接路径直接返回（调用方据此区分「无需处理」）；Windows Junction 不是
    ``is_symlink()``，用 ``rmdir`` 只移除链接、不动目标目录内容。

    Args:
        path: 要移除的链接路径。
    """
    target = Path(path)
    if not is_link(target):
        return
    if target.is_symlink() or not target.is_dir():
        target.unlink()
    else:
        target.rmdir()
