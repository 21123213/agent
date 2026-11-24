"""
Workspace 生命周期清理。

策略（产品约定）：
- TTL 到期：删磁盘 + soft_delete 元数据
- 删会话：清该 session 目录与行
- 上传前：若会话/用户用量 ≥ soft_gc_ratio，先跑过期 GC；仍超限则拒绝上传
- 孤儿：扫 ``.tmp`` 下超过 1 小时的 staging 文件并删除（准事务兜底）

不做完整 harness 快照；写出失败靠 staging abort + 本 GC。
"""
from __future__ import annotations

import logging
import shutil
import time
from pathlib import Path
from typing import Any

from app.agents.workspace import paths as wsp
from app.agents.workspace.ops_log import log_op
from app.infra import workspace_repo
from app.settings import get_settings

logger = logging.getLogger(__name__)


def purge_session_files(
    *, unit_id: int, user_id: int, session_id: str, request_id: str | None = None
) -> dict[str, Any]:
    """删会话时调用：磁盘 rmtree + 元数据 soft_delete。"""
    n = workspace_repo.soft_delete_session(session_id)
    removed = False
    try:
        root = (
            wsp.workspace_root()
            / str(int(unit_id))
            / str(int(user_id))
            / session_id.strip()
        )
        if root.is_dir():
            shutil.rmtree(root, ignore_errors=True)
            removed = True
    except Exception as exc:
        logger.warning("purge_session_files disk failed: %s", exc)
    log_op(
        session_id=session_id,
        user_id=user_id,
        unit_id=unit_id,
        op="gc",
        status="ok",
        step="purge_session",
        request_id=request_id,
        extra={"soft_deleted_rows": n, "disk_removed": removed},
    )
    return {"soft_deleted": n, "disk_removed": removed}


def gc_expired(limit: int = 200) -> dict[str, Any]:
    """清理过期附件与产物。"""
    rows = workspace_repo.list_expired(limit=limit)
    done = 0
    for meta in rows:
        try:
            _delete_one(meta, reason="ttl")
            done += 1
        except Exception as exc:
            logger.warning("gc_expired file_id=%s: %s", meta.get("id"), exc)
    orphans = gc_tmp_orphans()
    return {"expired_deleted": done, "tmp_orphans_deleted": orphans}


def gc_tmp_orphans(*, max_age_sec: int = 3600) -> int:
    """删除各会话 .tmp 下过期 staging 文件。"""
    root = wsp.workspace_root()
    if not root.is_dir():
        return 0
    now = time.time()
    n = 0
    for tmp in root.glob("*/*/*/.tmp/*"):
        try:
            if tmp.is_file() and now - tmp.stat().st_mtime > max_age_sec:
                tmp.unlink(missing_ok=True)
                n += 1
        except OSError:
            continue
    return n


def _delete_one(meta: dict[str, Any], *, reason: str) -> None:
    fid = int(meta["id"])
    unit_id = int(meta["unit_id"])
    user_id = int(meta["user_id"])
    session_id = str(meta["session_id"])
    try:
        root = wsp.session_root(unit_id, user_id, session_id)
        for key in ("rel_path", "extract_rel_path"):
            rel = meta.get(key)
            if not rel:
                continue
            try:
                p = wsp.resolve_under_session(root, str(rel))
                if p.is_file():
                    p.unlink()
            except ValueError:
                continue
    except Exception as exc:
        logger.warning("disk delete file_id=%s: %s", fid, exc)
    workspace_repo.soft_delete(fid)
    log_op(
        session_id=session_id,
        user_id=user_id,
        unit_id=unit_id,
        op="gc",
        status="ok",
        file_id=fid,
        step=reason,
    )


def check_quota_or_raise(
    *,
    unit_id: int,
    user_id: int,
    session_id: str,
    incoming_bytes: int,
) -> None:
    """
    上传前配额检查。

    达到 soft_gc_ratio 时先 ``gc_expired``；仍超限则 ValueError（API 转 400）。
    """
    s = get_settings()
    # 先清过期，给用户腾空间
    sess = workspace_repo.session_bytes(session_id)
    user = workspace_repo.user_bytes(user_id, unit_id)
    soft_s = int(s.workspace_session_max_bytes * float(s.workspace_soft_gc_ratio))
    soft_u = int(s.workspace_user_max_bytes * float(s.workspace_soft_gc_ratio))
    if sess >= soft_s or user >= soft_u:
        gc_expired(limit=100)

    sess = workspace_repo.session_bytes(session_id)
    user = workspace_repo.user_bytes(user_id, unit_id)
    count = workspace_repo.session_file_count(session_id)

    if incoming_bytes > int(s.workspace_max_file_bytes):
        raise ValueError(
            f"单文件超过上限（{s.workspace_max_file_bytes} 字节）"
        )
    if count >= int(s.workspace_session_max_files):
        raise ValueError(
            f"本会话文件数已满（{s.workspace_session_max_files}）。"
            "旧附件将按 TTL 自动清理，也可新开会话。"
        )
    if sess + incoming_bytes > int(s.workspace_session_max_bytes):
        raise ValueError(
            "本会话附件容量不足。系统会按过期策略自动清理；也可新开会话后重试。"
        )
    if user + incoming_bytes > int(s.workspace_user_max_bytes):
        raise ValueError(
            "账号附件总容量不足。系统将清理过期文件；也可删除旧会话后重试。"
        )
