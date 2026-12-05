"""本地下载文件操作与单段 HTTP Range 解析。"""

import mimetypes
import os
from pathlib import Path
import re
import stat
import subprocess


_MISSING = "文件不存在或已被移动"


def is_path_allowed(file_path: Path, allowed_roots: list[Path]) -> bool:
    """按真实路径判断文件是否位于允许目录内。"""
    try:
        target = file_path.resolve()
        return any(root.resolve() in target.parents for root in allowed_roots)
    except (OSError, RuntimeError, ValueError):
        return False


def open_in_explorer(file_path: Path) -> tuple[bool, str]:
    try:
        target = file_path.resolve()
        if target.is_file():
            args = ["/select,", str(target)]
        else:
            directory = target if target.is_dir() else target.parent
            if not directory.is_dir():
                return False, _MISSING
            args = [str(directory)]
        if os.name != "nt":
            return False, "此功能仅支持 Windows"
        subprocess.Popen(["explorer.exe", *args])
    except (OSError, RuntimeError, ValueError):
        return False, "无法打开资源管理器"
    return True, "已打开资源管理器"


def delete_local_file(file_path: Path, allowed_roots: list[Path]) -> tuple[bool, str]:
    if not is_path_allowed(file_path, allowed_roots):
        return False, "文件不在允许的目录内"
    try:
        # unlink 操作的是目录项，链接自身的位置也必须在允许范围内。
        entry = file_path.parent.resolve() / file_path.name
        if not any(root.resolve() in entry.parents for root in allowed_roots):
            return False, "文件不在允许的目录内"
        if not entry.is_file():
            return False, _MISSING
        entry.unlink()
    except FileNotFoundError:
        return False, _MISSING
    except (OSError, RuntimeError, ValueError):
        return False, "无法删除文件"
    return True, "文件已删除"


def inspect_file(file_path: Path) -> dict:
    try:
        info = file_path.stat()
        exists = stat.S_ISREG(info.st_mode)
        size = info.st_size if exists else 0
    except (FileNotFoundError, NotADirectoryError):
        exists, size = False, 0
    mime_type = mimetypes.guess_type(file_path.name)[0] or "application/octet-stream"
    return {"exists": exists, "size": size, "mime_type": mime_type, "name": file_path.name}


def parse_range_header(range_header: str | None, file_size: int) -> tuple[int, int] | None:
    """无头返回 None，合法单段返回含首尾的字节区间，非法或不可满足时抛 ValueError。"""
    if range_header is None:
        return None
    match = re.fullmatch(r"bytes=([0-9]*)-([0-9]*)", range_header.strip(" \t"), re.I | re.ASCII)
    if not match or file_size <= 0:
        raise ValueError("无效的字节范围")
    first, last = match.groups()
    if not first:
        if not last or int(last) == 0:
            raise ValueError("无效的后缀范围")
        return max(0, file_size - int(last)), file_size - 1
    start = int(first)
    end = min(int(last), file_size - 1) if last else file_size - 1
    if start > end:
        raise ValueError("字节范围超出文件或顺序错误")
    return start, end
