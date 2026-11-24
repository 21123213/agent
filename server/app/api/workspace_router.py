"""
会话 Workspace HTTP API（与 /api/files 知识库入库分离）。

POST   /api/workspace/sessions/{session_id}/upload
GET    /api/workspace/sessions/{session_id}/files
GET    /api/workspace/sessions/{session_id}/files/{file_id}/download
DELETE /api/workspace/sessions/{session_id}/files/{file_id}   # 可选：上传后立刻取消
POST   /api/workspace/gc   # 运维/定时：过期与 tmp 孤儿
"""
from __future__ import annotations

import logging
from pathlib import Path

from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.responses import FileResponse

from app.agents.workspace import paths as wsp
from app.agents.workspace.enqueue import enqueue_extract
from app.agents.workspace.gc import purge_session_files
from app.agents.workspace.service import list_files, run_gc, save_upload
from app.api.schemas_workspace import (
    MessageResponse,
    WorkspaceFileOut,
    WorkspaceListResponse,
    WorkspaceUploadItem,
    WorkspaceUploadResponse,
)
from app.common.permissions import require_admin
from app.common.security import get_current_user
from app.infra import chat_repo, workspace_repo
from app.infra.db import run_in_thread
from app.settings import get_settings

logger = logging.getLogger(__name__)
router = APIRouter(prefix="/api/workspace", tags=["会话工作区"])


def _assert_session_owner(session_id: str, user: dict) -> dict:
    row = chat_repo.get_session(session_id)
    if not row:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "会话不存在")
    if int(row["user_id"]) != int(user["id"]):
        raise HTTPException(status.HTTP_403_FORBIDDEN, "无权访问该会话")
    return row


@router.post(
    "/sessions/{session_id}/upload",
    response_model=WorkspaceUploadResponse,
)
async def upload_workspace_files(
    session_id: str,
    files: list[UploadFile] = File(...),
    current_user: dict = Depends(get_current_user),
):
    """上传到会话 inbox，异步抽取文本（不进知识库）。"""
    await run_in_thread(_assert_session_owner, session_id, current_user)
    unit_id = int(current_user["unit_id"])
    user_id = int(current_user["id"])
    s = get_settings()
    items: list[WorkspaceUploadItem] = []
    # 本批上传共用一个 request_id，便于与 chat 轮次的 reasoner request_id 区分、同批对账
    from app.common import tracing as rag_trace

    upload_request_id = rag_trace.new_request_id()

    for upload in files:
        name = upload.filename or "unknown"
        try:
            data = await upload.read()
            if len(data) > int(s.workspace_max_file_bytes):
                items.append(
                    WorkspaceUploadItem(
                        original_filename=name,
                        ok=False,
                        error=f"超过单文件上限 {s.workspace_max_file_bytes} 字节",
                    )
                )
                continue

            def _save() -> dict:
                return save_upload(
                    unit_id=unit_id,
                    user_id=user_id,
                    session_id=session_id,
                    filename=name,
                    data=data,
                    mime_type=upload.content_type,
                    request_id=upload_request_id,
                )

            meta = await run_in_thread(_save)
            enqueue_extract(int(meta["id"]))
            items.append(
                WorkspaceUploadItem(
                    id=meta["id"],
                    original_filename=name,
                    ok=True,
                    extract_status=meta.get("extract_status"),
                    rel_path=meta.get("rel_path"),
                    size_bytes=meta.get("size_bytes"),
                )
            )
        except ValueError as exc:
            items.append(
                WorkspaceUploadItem(
                    original_filename=name, ok=False, error=str(exc)
                )
            )
        except Exception as exc:
            logger.exception("workspace upload failed")
            items.append(
                WorkspaceUploadItem(
                    original_filename=name, ok=False, error=str(exc)
                )
            )

    return WorkspaceUploadResponse(items=items, session_id=session_id)


@router.get(
    "/sessions/{session_id}/files",
    response_model=WorkspaceListResponse,
)
async def list_workspace_files(
    session_id: str,
    scope: str = "pending",
    current_user: dict = Depends(get_current_user),
):
    """
    scope=pending 本轮待发送暂存（默认）；
    session=已绑定历史；all=全部未删。
    """
    await run_in_thread(_assert_session_owner, session_id, current_user)
    sc = (scope or "pending").strip().lower()
    if sc not in ("pending", "session", "all", "turn"):
        sc = "pending"

    def _list() -> list[dict]:
        return list_files(
            unit_id=int(current_user["unit_id"]),
            user_id=int(current_user["id"]),
            session_id=session_id,
            scope=sc,
        )

    rows = await run_in_thread(_list)
    return WorkspaceListResponse(
        session_id=session_id,
        files=[WorkspaceFileOut(**r) for r in rows],
    )


@router.get("/sessions/{session_id}/files/{file_id}/download")
async def download_workspace_file(
    session_id: str,
    file_id: int,
    current_user: dict = Depends(get_current_user),
):
    await run_in_thread(_assert_session_owner, session_id, current_user)

    def _path() -> tuple[Path, str]:
        meta = workspace_repo.get_by_id(int(file_id))
        if not meta or str(meta["session_id"]) != session_id:
            raise FileNotFoundError("文件不存在")
        if int(meta["user_id"]) != int(current_user["id"]):
            raise PermissionError("无权下载")
        root = wsp.session_root(
            int(meta["unit_id"]), int(meta["user_id"]), session_id
        )
        path = wsp.resolve_under_session(root, str(meta["rel_path"]))
        if not path.is_file():
            raise FileNotFoundError("磁盘文件缺失")
        return path, str(meta.get("original_filename") or path.name)

    try:
        path, filename = await run_in_thread(_path)
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc

    return FileResponse(
        path,
        filename=filename,
        media_type="application/octet-stream",
    )


@router.delete(
    "/sessions/{session_id}/files/{file_id}",
    response_model=MessageResponse,
)
async def delete_workspace_file(
    session_id: str,
    file_id: int,
    current_user: dict = Depends(get_current_user),
):
    """上传后立刻取消等场景；主清理仍靠 TTL/删会话。"""
    await run_in_thread(_assert_session_owner, session_id, current_user)

    def _del() -> None:
        meta = workspace_repo.get_by_id(int(file_id))
        if not meta or str(meta["session_id"]) != session_id:
            raise FileNotFoundError("文件不存在")
        if int(meta["user_id"]) != int(current_user["id"]):
            raise PermissionError("无权删除")
        root = wsp.session_root(
            int(meta["unit_id"]), int(meta["user_id"]), session_id
        )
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
        workspace_repo.soft_delete(int(file_id))

    try:
        await run_in_thread(_del)
    except FileNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, str(exc)) from exc
    except PermissionError as exc:
        raise HTTPException(status.HTTP_403_FORBIDDEN, str(exc)) from exc
    return MessageResponse(message="deleted")


@router.post("/gc", response_model=MessageResponse)
async def workspace_gc(current_user: dict = Depends(get_current_user)):
    """过期清理 + tmp 孤儿。仅 admin；前端用户管理 Tab 手动触发。"""
    require_admin(current_user)
    result = await run_in_thread(run_gc)
    return MessageResponse(message="gc ok", data=result)


# 供 reasoner 删会话复用
def purge_workspace_for_session(session_id: str, user: dict | None = None) -> None:
    row = chat_repo.get_session(session_id)
    if not row:
        return
    purge_session_files(
        unit_id=int(row["unit_id"]),
        user_id=int(row["user_id"]),
        session_id=session_id,
    )
