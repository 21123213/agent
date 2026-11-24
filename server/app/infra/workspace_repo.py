"""
Workspace 元数据仓储（MySQL）。

磁盘真相在 ``agents.workspace.paths``；本模块只记清单、状态、过期时间，供鉴权与 GC。
文件按「轮次」绑定：``bound_request_id`` / ``message_id``；未绑定仅为发送前暂存。
"""
from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Any, Optional, Sequence

from app.infra.db import execute, fetch_all, fetch_one
from app.settings import get_settings


def _expires_at(days: int | None = None) -> datetime:
    d = int(days if days is not None else get_settings().workspace_ttl_days)
    return datetime.now() + timedelta(days=max(1, d))


def insert_file(
    *,
    unit_id: int,
    user_id: int,
    session_id: str,
    kind: str,
    original_filename: str,
    stored_name: str,
    rel_path: str,
    mime_type: str | None,
    file_type: str | None,
    size_bytes: int,
    status: str = "uploaded",
    extract_status: str | None = "pending",
    extract_rel_path: str | None = None,
    expires_at: datetime | None = None,
    bound_request_id: str | None = None,
    message_id: int | None = None,
) -> int:
    exp = expires_at or _expires_at()
    return int(
        execute(
            "INSERT INTO ws_files ("
            "unit_id,user_id,session_id,kind,original_filename,stored_name,rel_path,"
            "mime_type,file_type,size_bytes,status,extract_status,extract_rel_path,"
            "bound_request_id,message_id,expires_at"
            ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                int(unit_id),
                int(user_id),
                session_id,
                kind,
                original_filename,
                stored_name,
                rel_path,
                mime_type,
                file_type,
                int(size_bytes),
                status,
                extract_status,
                extract_rel_path,
                (bound_request_id or None),
                int(message_id) if message_id is not None else None,
                exp,
            ),
        )
    )


def get_by_id(file_id: int) -> Optional[dict[str, Any]]:
    return fetch_one(
        "SELECT * FROM ws_files WHERE id=%s AND deleted_at IS NULL",
        (int(file_id),),
    )


def list_session_files(
    session_id: str,
    *,
    kinds: list[str] | None = None,
    include_deleted: bool = False,
    scope: str | None = None,
    bound_request_id: str | None = None,
    file_ids: Sequence[int] | None = None,
) -> list[dict[str, Any]]:
    """
    scope:
      - pending: 未绑定（发送前暂存）
      - turn: 本轮 bound_request_id（或显式 file_ids）
      - session / None: 已绑定（有 request 或 message）；None 且无其它过滤时兼容旧「全量」
      - all: 未删全部（含 pending）
    """
    sql = "SELECT * FROM ws_files WHERE session_id=%s"
    params: list[Any] = [session_id]
    if not include_deleted:
        sql += " AND deleted_at IS NULL AND status <> 'deleted'"
    if kinds:
        placeholders = ",".join(["%s"] * len(kinds))
        sql += f" AND kind IN ({placeholders})"
        params.extend(kinds)

    sc = (scope or "").strip().lower()
    if sc == "pending":
        sql += (
            " AND (bound_request_id IS NULL OR bound_request_id = '') "
            "AND message_id IS NULL"
        )
    elif sc == "turn":
        rid = (bound_request_id or "").strip()
        ids = [int(x) for x in (file_ids or []) if int(x) > 0]
        if rid and ids:
            ph = ",".join(["%s"] * len(ids))
            sql += (
                f" AND (bound_request_id=%s OR id IN ({ph}))"
            )
            params.append(rid)
            params.extend(ids)
        elif rid:
            sql += " AND bound_request_id=%s"
            params.append(rid)
        elif ids:
            ph = ",".join(["%s"] * len(ids))
            sql += f" AND id IN ({ph})"
            params.extend(ids)
        else:
            # 无本轮附件 → 空集
            sql += " AND 1=0"
    elif sc == "session":
        sql += (
            " AND ((bound_request_id IS NOT NULL AND bound_request_id <> '') "
            "OR message_id IS NOT NULL)"
        )
    elif sc == "all":
        pass
    elif file_ids:
        ids = [int(x) for x in file_ids if int(x) > 0]
        if ids:
            ph = ",".join(["%s"] * len(ids))
            sql += f" AND id IN ({ph})"
            params.extend(ids)
        else:
            sql += " AND 1=0"
    elif bound_request_id:
        sql += " AND bound_request_id=%s"
        params.append(bound_request_id)

    sql += " ORDER BY id ASC"
    return fetch_all(sql, tuple(params))


def bind_files_to_request(
    *,
    session_id: str,
    user_id: int,
    file_ids: Sequence[int],
    request_id: str,
) -> list[dict[str, Any]]:
    """把暂存 inbox 绑到本轮 request_id；校验归属。返回绑定成功的行。"""
    rid = (request_id or "").strip()
    if not rid:
        raise ValueError("request_id 不能为空")
    ids = [int(x) for x in file_ids if int(x) > 0]
    if not ids:
        return []
    ph = ",".join(["%s"] * len(ids))
    rows = fetch_all(
        f"SELECT * FROM ws_files WHERE session_id=%s AND id IN ({ph}) "
        "AND deleted_at IS NULL AND status <> 'deleted'",
        (session_id, *ids),
    )
    bound: list[dict[str, Any]] = []
    for r in rows:
        if int(r["user_id"]) != int(user_id):
            continue
        execute(
            "UPDATE ws_files SET bound_request_id=%s WHERE id=%s",
            (rid, int(r["id"])),
        )
        r = dict(r)
        r["bound_request_id"] = rid
        bound.append(r)
    return bound


def stamp_message_id_for_request(
    *,
    session_id: str,
    request_id: str,
    message_id: int,
) -> int:
    rid = (request_id or "").strip()
    if not rid:
        return 0
    return int(
        execute(
            "UPDATE ws_files SET message_id=%s "
            "WHERE session_id=%s AND bound_request_id=%s "
            "AND deleted_at IS NULL AND (message_id IS NULL)",
            (int(message_id), session_id, rid),
        )
        or 0
    )


def soft_delete_unbound(
    *,
    session_id: str | None = None,
    keep_ids: Sequence[int] | None = None,
) -> int:
    """软删未绑定文件；可选保留 keep_ids（极少用）。"""
    sql = (
        "UPDATE ws_files SET status='deleted', deleted_at=NOW() "
        "WHERE deleted_at IS NULL AND status <> 'deleted' "
        "AND (bound_request_id IS NULL OR bound_request_id = '') "
        "AND message_id IS NULL"
    )
    params: list[Any] = []
    if session_id:
        sql += " AND session_id=%s"
        params.append(session_id)
    keep = [int(x) for x in (keep_ids or []) if int(x) > 0]
    if keep:
        ph = ",".join(["%s"] * len(keep))
        sql += f" AND id NOT IN ({ph})"
        params.extend(keep)
    return int(execute(sql, tuple(params) if params else None) or 0)


def update_extract(
    file_id: int,
    *,
    extract_status: str,
    extract_rel_path: str | None = None,
    extract_error: str | None = None,
    token_estimate: int | None = None,
    status: str | None = None,
) -> None:
    fields = ["extract_status=%s", "extract_error=%s"]
    params: list[Any] = [extract_status, extract_error]
    if extract_rel_path is not None:
        fields.append("extract_rel_path=%s")
        params.append(extract_rel_path)
    if token_estimate is not None:
        fields.append("token_estimate=%s")
        params.append(int(token_estimate))
    if status is not None:
        fields.append("status=%s")
        params.append(status)
    params.append(int(file_id))
    execute(
        f"UPDATE ws_files SET {', '.join(fields)} WHERE id=%s",
        tuple(params),
    )


def soft_delete(file_id: int) -> None:
    execute(
        "UPDATE ws_files SET status='deleted', deleted_at=NOW() WHERE id=%s",
        (int(file_id),),
    )


def soft_delete_session(session_id: str) -> int:
    return int(
        execute(
            "UPDATE ws_files SET status='deleted', deleted_at=NOW() "
            "WHERE session_id=%s AND deleted_at IS NULL",
            (session_id,),
        )
        or 0
    )


def session_bytes(session_id: str) -> int:
    row = fetch_one(
        "SELECT COALESCE(SUM(size_bytes),0) AS s FROM ws_files "
        "WHERE session_id=%s AND deleted_at IS NULL AND status<>'deleted'",
        (session_id,),
    )
    return int((row or {}).get("s") or 0)


def session_file_count(session_id: str) -> int:
    row = fetch_one(
        "SELECT COUNT(*) AS c FROM ws_files "
        "WHERE session_id=%s AND deleted_at IS NULL AND status<>'deleted'",
        (session_id,),
    )
    return int((row or {}).get("c") or 0)


def user_bytes(user_id: int, unit_id: int) -> int:
    row = fetch_one(
        "SELECT COALESCE(SUM(size_bytes),0) AS s FROM ws_files "
        "WHERE user_id=%s AND unit_id=%s AND deleted_at IS NULL AND status<>'deleted'",
        (int(user_id), int(unit_id)),
    )
    return int((row or {}).get("s") or 0)


def list_expired(limit: int = 200) -> list[dict[str, Any]]:
    return fetch_all(
        "SELECT * FROM ws_files WHERE deleted_at IS NULL AND expires_at < NOW() "
        "AND status<>'deleted' ORDER BY expires_at ASC LIMIT %s",
        (int(limit),),
    )


def insert_op(
    *,
    request_id: str | None,
    session_id: str,
    user_id: int,
    unit_id: int,
    op: str,
    status: str,
    file_id: int | None = None,
    step: str | None = None,
    error_code: str | None = None,
    error_detail: str | None = None,
    model: str | None = "none",
    token_in: int | None = None,
    token_out: int | None = None,
    latency_ms: int | None = None,
    extra: dict[str, Any] | None = None,
) -> int:
    extra_json = json.dumps(extra, ensure_ascii=False) if extra else None
    return int(
        execute(
            "INSERT INTO ws_ops ("
            "request_id,session_id,user_id,unit_id,op,file_id,step,status,"
            "error_code,error_detail,model,token_in,token_out,latency_ms,extra_json"
            ") VALUES (%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s,%s)",
            (
                request_id,
                session_id,
                int(user_id),
                int(unit_id),
                op,
                int(file_id) if file_id is not None else None,
                step,
                status,
                error_code,
                (error_detail or "")[:4000] if error_detail else None,
                model,
                token_in,
                token_out,
                latency_ms,
                extra_json,
            ),
        )
    )
