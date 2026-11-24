"""
Workspace 技能工具：ws_list / ws_read / ws_write。

默认只看见本轮绑定附件（scope=turn）；可用 scope=session 看本会话已绑定历史。
写出失败时用 FAST 副模型修 JSON，审计进 ws_ops，不进短记忆。
"""
from __future__ import annotations

import asyncio
import json
import logging
from typing import Annotated, Any, Optional

from langchain_core.tools import StructuredTool, tool

from app.agents.reasoner.tools.core import _wrap_async
from app.agents.workspace import context as ws_ctx
from app.agents.workspace import service as ws_svc

logger = logging.getLogger(__name__)

_WRITE_SCHEMA_HINT = """
{
  "format": "xlsx" | "md",          // 可选；不写则按用户问题启发式
  "title": "文件标题",
  "filename": "可选文件名",
  "markdown": "md 正文（format=md 时）",
  "notes": "可选备注",
  "sheets": [                       // format=xlsx 时
    {
      "name": "Sheet1",
      "columns": ["列A", "列B"],
      "rows": [["v1","v2"], {"列A":1,"列B":2}]
    }
  ],
  "tables": []                      // 亦可，会映射为 sheets / md 表
}
"""


def build_workspace_tools() -> list[StructuredTool]:
    @tool("ws_list")
    async def ws_list(
        kind: Annotated[
            str, "可选：inbox / out / draft；空=全部"
        ] = "",
        scope: Annotated[
            str,
            "turn=本轮附件与产物（默认）；session=本会话已绑定历史；勿用 pending",
        ] = "",
    ) -> str:
        """列出工作区文件。默认仅本轮；需要历史附件时再 scope=session。"""

        async def _run() -> str:
            ctx = ws_ctx.require()
            sc = (scope or "").strip().lower() or (ctx.list_scope or "turn")
            if sc not in ("turn", "session", "all"):
                sc = "turn"
            rows = await asyncio.to_thread(
                ws_svc.list_files,
                unit_id=ctx.unit_id,
                user_id=ctx.user_id,
                session_id=ctx.session_id,
                kind=(kind or "").strip() or None,
                scope=sc,
                bound_request_id=ctx.request_id or None,
                file_ids=list(ctx.attachment_ids or []) or None,
            )
            return json.dumps(
                {
                    "ok": True,
                    "scope": sc,
                    "count": len(rows),
                    "files": rows,
                    "hint": (
                        "请先确认 extract_status=ready 再 ws_read；"
                        "只依据读到的本轮/已列文件作答，勿臆造行程。"
                    ),
                },
                ensure_ascii=False,
                default=str,
            )

        return await _wrap_async("ws_list", _run)

    @tool("ws_read")
    async def ws_read(
        file_id: Annotated[int, "ws_list 返回的文件 id；优先用 id"] = 0,
        rel_path: Annotated[
            str, "可选逻辑路径，如 inbox/a.pdf；file_id 优先"
        ] = "",
        offset: Annotated[int, "字符偏移，默认 0"] = 0,
        limit: Annotated[
            int, "字符长度；0=在压缩阈值内尽量多返回"
        ] = 0,
        query: Annotated[
            str, "用户问题摘要，供超长文本压缩时相关性取舍"
        ] = "",
    ) -> str:
        """
        读取已抽取的文本（不是二进制）。
        大文件请分页（offset/limit）；超过服务端 token 阈值会自动压缩。
        """

        async def _run() -> str:
            ctx = ws_ctx.require()
            try:
                result = await asyncio.to_thread(
                    ws_svc.read_file_text,
                    unit_id=ctx.unit_id,
                    user_id=ctx.user_id,
                    session_id=ctx.session_id,
                    file_id=int(file_id) if file_id else None,
                    rel_path=(rel_path or "").strip() or None,
                    offset=int(offset or 0),
                    limit=int(limit or 0),
                    user_query=(query or ctx.user_query or ""),
                    request_id=ctx.request_id,
                )
            except Exception as exc:
                return json.dumps(
                    {"ok": False, "error": str(exc)}, ensure_ascii=False
                )
            return json.dumps(result, ensure_ascii=False, default=str)

        return await _wrap_async("ws_read", _run)

    @tool("ws_write")
    async def ws_write(
        payload_json: Annotated[
            str,
            "结构化 JSON 字符串（见技能说明）。报表用 sheets；说明用 markdown。",
        ],
        format_hint: Annotated[
            str, "xlsx 或 md；空则按用户问题自动选"
        ] = "",
    ) -> str:
        """
        将结构化内容写成会话产物（xlsx 或 md），返回下载路径。
        不要把二进制塞进对话；成功后把 download_path 告诉用户即可。
        """

        async def _run() -> str:
            ctx = ws_ctx.require()
            raw = payload_json or ""
            result = await asyncio.to_thread(
                ws_svc.write_artifact,
                unit_id=ctx.unit_id,
                user_id=ctx.user_id,
                session_id=ctx.session_id,
                payload=raw,
                format_hint=(format_hint or "").strip() or None,
                user_query=ctx.user_query,
                request_id=ctx.request_id,
            )
            # 失败则副模型修一次 JSON 再写（不进短记忆）
            if not result.get("ok") and result.get("error_code") in (
                "INVALID_JSON",
                "INVALID_PAYLOAD",
            ):
                from app.agents.workspace.ops_log import log_op
                from app.agents.workspace.service import repair_payload_json

                fixed, meta = await asyncio.to_thread(
                    repair_payload_json,
                    raw,
                    _WRITE_SCHEMA_HINT,
                    str(result.get("error") or ""),
                )
                log_op(
                    session_id=ctx.session_id,
                    user_id=ctx.user_id,
                    unit_id=ctx.unit_id,
                    op="repair",
                    status="ok" if fixed else "fail",
                    step="repair_json",
                    model=str(meta.get("model") or "fast"),
                    request_id=ctx.request_id,
                    error_detail=None if fixed else str(meta.get("error")),
                )
                if fixed:
                    result = await asyncio.to_thread(
                        ws_svc.write_artifact,
                        unit_id=ctx.unit_id,
                        user_id=ctx.user_id,
                        session_id=ctx.session_id,
                        payload=fixed,
                        format_hint=(format_hint or "").strip() or None,
                        user_query=ctx.user_query,
                        request_id=ctx.request_id,
                    )
            return json.dumps(result, ensure_ascii=False, default=str)

        return await _wrap_async("ws_write", _run)

    return [ws_list, ws_read, ws_write]
