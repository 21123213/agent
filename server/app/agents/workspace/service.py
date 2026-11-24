"""
Workspace 业务编排：上传、列表、按范围读、写出产物。

供 API 与 reasoner 工具共用，避免两套逻辑。
"""
from __future__ import annotations

import json
import logging
import mimetypes
from pathlib import Path
from typing import Any, Optional

from app.agents.rag.memory.session_memory import estimate_tokens
from app.agents.workspace import paths as wsp
from app.agents.workspace.compress import compress_extract, needs_compress
from app.agents.workspace.gc import check_quota_or_raise, gc_expired
from app.agents.workspace.ops_log import log_op, timed_op
from app.agents.workspace.render import (
    abort_staging,
    choose_format,
    commit_staging,
    render_to_staging,
)
from app.infra import workspace_repo
from app.settings import get_settings

logger = logging.getLogger(__name__)


def save_upload(
    *,
    unit_id: int,
    user_id: int,
    session_id: str,
    filename: str,
    data: bytes,
    mime_type: str | None = None,
    request_id: str | None = None,
) -> dict[str, Any]:
    """校验配额 → 写 inbox → 插元数据 → 调用方再 enqueue 抽取。"""
    s = get_settings()
    ext = Path(filename or "").suffix.lower()
    if ext not in s.workspace_allowed_ext_set:
        raise ValueError(f"不支持的文件类型: {ext or '(无扩展名)'}")

    check_quota_or_raise(
        unit_id=unit_id,
        user_id=user_id,
        session_id=session_id,
        incoming_bytes=len(data),
    )

    root = wsp.session_root(unit_id, user_id, session_id)
    stored = wsp.new_stored_name(filename)
    rel = f"inbox/{stored}"
    dest = wsp.resolve_under_session(root, rel)
    dest.write_bytes(data)

    mime = mime_type or mimetypes.guess_type(filename)[0]
    fid = workspace_repo.insert_file(
        unit_id=unit_id,
        user_id=user_id,
        session_id=session_id,
        kind="inbox",
        original_filename=filename,
        stored_name=stored,
        rel_path=rel,
        mime_type=mime,
        file_type=ext,
        size_bytes=len(data),
        status="uploaded",
        extract_status="pending",
    )
    # 预填 extract 路径（抽取任务写入）
    extract_rel = wsp.extract_rel_for(fid, filename)
    workspace_repo.update_extract(
        fid, extract_status="pending", extract_rel_path=extract_rel
    )

    log_op(
        session_id=session_id,
        user_id=user_id,
        unit_id=unit_id,
        op="upload",
        status="ok",
        file_id=fid,
        step="save_inbox",
        request_id=request_id,
        extra={"bytes": len(data), "rel": rel},
    )
    return {
        "id": fid,
        "original_filename": filename,
        "rel_path": rel,
        "size_bytes": len(data),
        "status": "uploaded",
        "extract_status": "pending",
    }


def _file_public(r: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": r["id"],
        "kind": r["kind"],
        "original_filename": r["original_filename"],
        "rel_path": r["rel_path"],
        "file_type": r.get("file_type"),
        "size_bytes": r.get("size_bytes"),
        "status": r.get("status"),
        "extract_status": r.get("extract_status"),
        "token_estimate": r.get("token_estimate"),
        "expires_at": r.get("expires_at"),
        "bound_request_id": r.get("bound_request_id"),
        "message_id": r.get("message_id"),
    }


def list_files(
    *,
    unit_id: int,
    user_id: int,
    session_id: str,
    kind: str | None = None,
    scope: str | None = "pending",
    bound_request_id: str | None = None,
    file_ids: list[int] | None = None,
) -> list[dict[str, Any]]:
    """
    默认 scope=pending（发送前暂存）。
    工具侧用 scope=turn + bound_request_id；会话库用 scope=session。
    """
    kinds = [kind] if kind else None
    rows = workspace_repo.list_session_files(
        session_id,
        kinds=kinds,
        scope=scope,
        bound_request_id=bound_request_id,
        file_ids=file_ids,
    )
    out = []
    for r in rows:
        if int(r["user_id"]) != int(user_id) or int(r["unit_id"]) != int(unit_id):
            continue
        out.append(_file_public(r))
    return out


def bind_turn_attachments(
    *,
    unit_id: int,
    user_id: int,
    session_id: str,
    file_ids: list[int],
    request_id: str,
    purge_other_pending: bool = True,
) -> list[dict[str, Any]]:
    """发送时绑定本轮附件；默认清掉同会话其它未发送的暂存。"""
    bound = workspace_repo.bind_files_to_request(
        session_id=session_id,
        user_id=user_id,
        file_ids=file_ids,
        request_id=request_id,
    )
    # 鉴权：unit 不一致的丢掉（极少）
    ok = [
        r
        for r in bound
        if int(r.get("unit_id") or 0) == int(unit_id)
    ]
    if purge_other_pending:
        keep = [int(r["id"]) for r in ok]
        workspace_repo.soft_delete_unbound(
            session_id=session_id, keep_ids=keep
        )
    return [_file_public(r) for r in ok]


def stamp_turn_message(
    *,
    session_id: str,
    request_id: str,
    message_id: int,
) -> int:
    return workspace_repo.stamp_message_id_for_request(
        session_id=session_id,
        request_id=request_id,
        message_id=message_id,
    )


_READY_EXTRACT = frozenset({"ready", "failed", "skipped"})


def attachment_extract_snapshot(
    *,
    unit_id: int,
    user_id: int,
    session_id: str,
    file_ids: list[int],
) -> dict[str, Any]:
    """本轮附件抽取快照：pending / failed / ready 计数（供发送前等待）。"""
    ids = [int(x) for x in file_ids if int(x) > 0]
    if not ids:
        return {
            "total": 0,
            "pending": [],
            "failed": [],
            "ready": True,
        }
    rows = list_files(
        unit_id=unit_id,
        user_id=user_id,
        session_id=session_id,
        scope="all",
        file_ids=ids,
    )
    pending: list[dict[str, Any]] = []
    failed: list[dict[str, Any]] = []
    for r in rows:
        if str(r.get("kind") or "") == "out":
            continue
        st = str(r.get("extract_status") or "")
        if st == "failed":
            failed.append(r)
        elif st not in _READY_EXTRACT:
            pending.append(r)
    return {
        "total": len(rows),
        "pending": [
            {"id": r["id"], "name": r.get("original_filename"), "extract_status": r.get("extract_status")}
            for r in pending
        ],
        "failed": [
            {"id": r["id"], "name": r.get("original_filename"), "extract_error": r.get("extract_error")}
            for r in failed
        ],
        "ready": len(pending) == 0,
    }


def read_file_text(
    *,
    unit_id: int,
    user_id: int,
    session_id: str,
    file_id: int | None = None,
    rel_path: str | None = None,
    offset: int = 0,
    limit: int = 0,
    user_query: str = "",
    request_id: str | None = None,
) -> dict[str, Any]:
    """
    读抽取文本（优先），可按字符 offset/limit 切片；超阈值则压缩。

    limit=0 表示「阈值内尽量多给，超则压缩整段后再截」。
    """
    meta = _resolve_meta(unit_id, user_id, session_id, file_id, rel_path)
    root = wsp.session_root(unit_id, user_id, session_id)

    with timed_op(
        session_id=session_id,
        user_id=user_id,
        unit_id=unit_id,
        op="read",
        file_id=int(meta["id"]),
        step="ws_read",
        request_id=request_id,
        model="none",
        extra={"rel": meta.get("rel_path")},
    ) as timer:
        extract_rel = meta.get("extract_rel_path")
        if not extract_rel or meta.get("extract_status") != "ready":
            timer.fail(
                "EXTRACT_NOT_READY",
                f"extract_status={meta.get('extract_status')}",
            )
            return {
                "ok": False,
                "error": "文件尚未抽取完成或抽取失败，请稍后重试或检查上传文件。",
                "file_id": meta["id"],
                "extract_status": meta.get("extract_status"),
                "extract_error": meta.get("extract_error"),
            }

        path = wsp.resolve_under_session(root, str(extract_rel))
        if not path.is_file():
            timer.fail("EXTRACT_MISSING", str(extract_rel))
            return {"ok": False, "error": "抽取文件缺失", "file_id": meta["id"]}

        text = path.read_text(encoding="utf-8", errors="ignore")
        off = max(0, int(offset or 0))
        lim = int(limit or 0)
        if lim > 0:
            slice_text = text[off : off + lim]
            truncated = off + lim < len(text)
        else:
            slice_text = text[off:] if off else text
            truncated = False

        compressed = False
        compress_meta: dict[str, Any] = {}
        if needs_compress(slice_text):
            slice_text, compress_meta = compress_extract(
                text=slice_text,
                file_type=str(meta.get("file_type") or ""),
                user_query=user_query,
            )
            compressed = not compress_meta.get("skipped", False)
            if compressed:
                log_op(
                    session_id=session_id,
                    user_id=user_id,
                    unit_id=unit_id,
                    op="compress",
                    status="ok" if not compress_meta.get("error") else "fail",
                    file_id=int(meta["id"]),
                    step="read_compress",
                    model=str(compress_meta.get("model") or "fast"),
                    token_in=compress_meta.get("token_in"),
                    token_out=compress_meta.get("token_out"),
                    request_id=request_id,
                    error_detail=compress_meta.get("error"),
                )

        timer.kwargs["extra"] = {
            **(timer.kwargs.get("extra") or {}),
            "compressed": compressed,
            "chars": len(slice_text),
            "tokens": estimate_tokens(slice_text),
        }
        return {
            "ok": True,
            "file_id": meta["id"],
            "original_filename": meta.get("original_filename"),
            "rel_path": meta.get("rel_path"),
            "offset": off,
            "limit": lim or None,
            "truncated": truncated or compressed,
            "compressed": compressed,
            "content": slice_text,
            "token_estimate": estimate_tokens(slice_text),
        }


def write_artifact(
    *,
    unit_id: int,
    user_id: int,
    session_id: str,
    payload: dict[str, Any] | str,
    format_hint: str | None = None,
    user_query: str = "",
    request_id: str | None = None,
) -> dict[str, Any]:
    """
    结构化写出：JSON → staging → commit。

    若 payload 非法，由调用方（工具层）可先用副模型 repair；本函数只做一次渲染。
    """
    if isinstance(payload, str):
        try:
            payload = json.loads(payload)
        except json.JSONDecodeError as exc:
            return {
                "ok": False,
                "error_code": "INVALID_JSON",
                "error": f"payload 不是合法 JSON: {exc}",
            }
    if not isinstance(payload, dict):
        return {"ok": False, "error_code": "INVALID_PAYLOAD", "error": "payload 须为对象"}

    fmt = choose_format(user_query, format_hint or payload.get("format"))
    root = wsp.session_root(unit_id, user_id, session_id)
    staging: Path | None = None

    with timed_op(
        session_id=session_id,
        user_id=user_id,
        unit_id=unit_id,
        op="write",
        step=f"render_{fmt}",
        request_id=request_id,
        model="none",
    ) as timer:
        try:
            staging, _stg_rel, final_name = render_to_staging(
                root,
                fmt=fmt,
                payload=payload,
                filename_hint=str(payload.get("filename") or payload.get("title") or ""),
            )
            out_abs, out_rel = commit_staging(root, staging, final_name)
            staging = None  # 已 move
            size = out_abs.stat().st_size
            # 产物写入后只记账；容量靠 TTL/GC，避免写成功却因配额抛错留下不一致
            fid = workspace_repo.insert_file(
                unit_id=unit_id,
                user_id=user_id,
                session_id=session_id,
                kind="out",
                original_filename=final_name,
                stored_name=out_abs.name,
                rel_path=out_rel,
                mime_type=None,
                file_type=Path(final_name).suffix.lower(),
                size_bytes=size,
                status="ready",
                extract_status="skipped",
                bound_request_id=(request_id or None),
            )
            timer.kwargs["file_id"] = fid
            timer.kwargs["extra"] = {"out_rel": out_rel, "format": fmt}
            return {
                "ok": True,
                "file_id": fid,
                "format": fmt,
                "rel_path": out_rel,
                "download_path": f"/api/workspace/sessions/{session_id}/files/{fid}/download",
                "original_filename": final_name,
                "size_bytes": size,
            }
        except Exception as exc:
            logger.exception("write_artifact failed")
            if staging is not None:
                abort_staging(staging)
            timer.fail(type(exc).__name__, str(exc))
            return {
                "ok": False,
                "error_code": type(exc).__name__,
                "error": str(exc),
            }


def repair_payload_json(
    raw: str, schema_hint: str, error: str
) -> tuple[Optional[dict[str, Any]], dict[str, Any]]:
    """
    副模型（FAST）修 JSON；不进入对话短记忆。
    返回 (dict|None, meta)。
    """
    from langchain_core.messages import HumanMessage, SystemMessage

    from app.common.llm_client import Purpose, invoke_chat

    system = SystemMessage(
        content=(
            "你是 JSON 修复器。只输出合法 JSON 对象，不要 Markdown 围栏。"
            "目标 schema 提示：\n" + schema_hint
        )
    )
    human = HumanMessage(
        content=f"错误：{error}\n\n待修原文：\n{raw[:30000]}"
    )
    try:
        out = invoke_chat(
            [system, human],
            purpose=Purpose.FAST,
            temperature=0,
            reason="workspace_repair_json",
            timeout=40.0,
        ).strip()
        if out.startswith("```"):
            out = out.strip("`")
            if out.startswith("json"):
                out = out[4:].lstrip()
        data = json.loads(out)
        if not isinstance(data, dict):
            return None, {"error": "not_object"}
        return data, {"model": "fast", "ok": True}
    except Exception as exc:
        return None, {"error": str(exc), "model": "fast"}


def _resolve_meta(
    unit_id: int,
    user_id: int,
    session_id: str,
    file_id: int | None,
    rel_path: str | None,
) -> dict[str, Any]:
    meta = None
    if file_id is not None:
        meta = workspace_repo.get_by_id(int(file_id))
    elif rel_path:
        for row in workspace_repo.list_session_files(session_id):
            if str(row.get("rel_path")) == rel_path or str(
                row.get("original_filename")
            ) == rel_path:
                meta = row
                break
    if not meta:
        raise ValueError("文件不存在")
    if (
        int(meta["user_id"]) != int(user_id)
        or int(meta["unit_id"]) != int(unit_id)
        or str(meta["session_id"]) != str(session_id)
    ):
        raise PermissionError("无权访问该文件")
    return meta


# 启动/运维可调用
def run_gc() -> dict[str, Any]:
    return gc_expired()
