"""
Workspace 工具上下文（类比 askdata/rag tool_context）。

由 ``tool_exec`` 在进入工具批前 bind；工具内 ``require()`` 取 session/user。
默认 list/read 范围为本轮附件（turn），不再暴露整会话 inbox 池。
"""
from __future__ import annotations

import contextvars
from dataclasses import dataclass, field
from typing import List, Optional


@dataclass
class WorkspaceToolContext:
    session_id: str
    user_id: int
    unit_id: int
    request_id: str = ""
    # 本轮用户问题，供压缩相关性与选 xlsx/md
    user_query: str = ""
    # 本轮绑定的附件 id（发送时传入）
    attachment_ids: List[int] = field(default_factory=list)
    # ws_list 默认范围：turn | session
    list_scope: str = "turn"


_ctx: contextvars.ContextVar[Optional[WorkspaceToolContext]] = contextvars.ContextVar(
    "workspace_tool_ctx", default=None
)


def bind(ctx: WorkspaceToolContext) -> contextvars.Token:
    return _ctx.set(ctx)


def reset(token: contextvars.Token) -> None:
    _ctx.reset(token)


def get() -> Optional[WorkspaceToolContext]:
    return _ctx.get()


def require() -> WorkspaceToolContext:
    ctx = _ctx.get()
    if ctx is None or not ctx.session_id:
        raise RuntimeError(
            "Workspace 工具上下文未绑定：请确认已启用 workspace skill，"
            "且 tool_exec 已 bind session/user。"
        )
    return ctx
