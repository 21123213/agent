"""Workspace API 模型。"""
from __future__ import annotations

from datetime import datetime
from typing import Any, Optional

from pydantic import BaseModel, Field


class WorkspaceFileOut(BaseModel):
    id: int
    kind: str
    original_filename: str
    rel_path: str
    file_type: Optional[str] = None
    size_bytes: Optional[int] = None
    status: Optional[str] = None
    extract_status: Optional[str] = None
    token_estimate: Optional[int] = None
    expires_at: Optional[datetime] = None
    bound_request_id: Optional[str] = None
    message_id: Optional[int] = None


class WorkspaceUploadItem(BaseModel):
    id: Optional[int] = None
    original_filename: str
    ok: bool = True
    error: Optional[str] = None
    extract_status: Optional[str] = None
    rel_path: Optional[str] = None
    size_bytes: Optional[int] = None


class WorkspaceUploadResponse(BaseModel):
    items: list[WorkspaceUploadItem]
    session_id: str


class WorkspaceListResponse(BaseModel):
    session_id: str
    files: list[WorkspaceFileOut]


class MessageResponse(BaseModel):
    success: bool = True
    message: str = "ok"
    data: Optional[dict[str, Any]] = None
