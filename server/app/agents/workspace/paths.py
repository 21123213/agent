"""
Workspace 路径约定与逃逸防护。

逻辑布局（相对会话根）::

    {workspace_root}/{unit_id}/{user_id}/{session_id}/
        inbox/          # 用户上传原件
        drafts/         # 中间稿（可选）
        out/            # 正式产物
        .extract/       # 抽取文本旁路（不给用户当「附件」展示）
        .tmp/           # 写出 staging；成功后 rename 到 out/，失败删除

工具与 API 只暴露逻辑相对路径（如 ``inbox/a.pdf``），禁止绝对路径与 ``..``。
"""
from __future__ import annotations

import re
import uuid
from pathlib import Path

from app.settings import get_settings

_SAFE_NAME = re.compile(r"[^\w.\u4e00-\u9fff\-]+", re.UNICODE)


def workspace_root() -> Path:
    root = get_settings().workspace_root_path
    root.mkdir(parents=True, exist_ok=True)
    return root


def session_root(unit_id: int, user_id: int, session_id: str) -> Path:
    """会话磁盘根；按 unit/user/session 隔离多租户。"""
    sid = (session_id or "").strip()
    if not sid or "/" in sid or "\\" in sid or ".." in sid:
        raise ValueError("非法 session_id")
    path = workspace_root() / str(int(unit_id)) / str(int(user_id)) / sid
    path.mkdir(parents=True, exist_ok=True)
    for sub in ("inbox", "drafts", "out", ".extract", ".tmp"):
        (path / sub).mkdir(parents=True, exist_ok=True)
    return path


def sanitize_filename(name: str) -> str:
    """保留可读文件名，去掉路径分隔与危险字符。"""
    base = Path(name or "unnamed").name.strip() or "unnamed"
    base = _SAFE_NAME.sub("_", base)
    return base[:180] or "unnamed"


def resolve_under_session(session_dir: Path, rel: str) -> Path:
    """
    把逻辑相对路径解析到会话目录下的真实 Path。

    拒绝：绝对路径、盘符、``..`` 逃逸。
    """
    raw = (rel or "").replace("\\", "/").strip().lstrip("/")
    if not raw or raw.startswith("..") or "/../" in f"/{raw}/":
        raise ValueError(f"非法相对路径: {rel!r}")
    if Path(raw).is_absolute() or (len(raw) >= 2 and raw[1] == ":"):
        raise ValueError(f"禁止绝对路径: {rel!r}")
    target = (session_dir / raw).resolve()
    root = session_dir.resolve()
    if root != target and root not in target.parents:
        raise ValueError(f"路径逃逸: {rel!r}")
    return target


def new_stored_name(original: str) -> str:
    """inbox 内存储名：uuid 前缀防撞名。"""
    safe = sanitize_filename(original)
    return f"{uuid.uuid4().hex[:12]}_{safe}"


def extract_rel_for(file_id: int, original: str) -> str:
    stem = Path(sanitize_filename(original)).stem or "doc"
    return f".extract/{int(file_id)}_{stem}.txt"


def staging_rel(artifact_id: str, ext: str) -> str:
    ext = ext if ext.startswith(".") else f".{ext}"
    return f".tmp/{artifact_id}{ext}"


def out_rel(filename: str) -> str:
    return f"out/{sanitize_filename(filename)}"
