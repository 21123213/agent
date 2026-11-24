"""
Workspace 操作审计。

双写（可关 jsonl）：
1. MySQL ``ws_ops`` — 可按 session/file 查询
2. ``logs/workspace/YYYYMMDD/{session}.jsonl`` — 便于 tail / 打包排查

**不进** Redis 短记忆、**不进** LangGraph 对话摘要。写文件修 JSON 的副模型往返只记这里。
"""
from __future__ import annotations

import json
import logging
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Optional

from app.infra import workspace_repo
from app.settings import get_settings

logger = logging.getLogger(__name__)


def log_op(
    *,
    session_id: str,
    user_id: int,
    unit_id: int,
    op: str,
    status: str,
    request_id: str | None = None,
    file_id: int | None = None,
    step: str | None = None,
    error_code: str | None = None,
    error_detail: str | None = None,
    model: str | None = "none",
    token_in: int | None = None,
    token_out: int | None = None,
    latency_ms: int | None = None,
    extra: dict[str, Any] | None = None,
) -> None:
    """尽力写入；审计失败不得打断主链路。"""
    try:
        workspace_repo.insert_op(
            request_id=request_id,
            session_id=session_id,
            user_id=user_id,
            unit_id=unit_id,
            op=op,
            status=status,
            file_id=file_id,
            step=step,
            error_code=error_code,
            error_detail=error_detail,
            model=model,
            token_in=token_in,
            token_out=token_out,
            latency_ms=latency_ms,
            extra=extra,
        )
    except Exception as exc:
        logger.warning("ws_ops mysql insert failed: %s", exc)

    s = get_settings()
    if not s.workspace_ops_jsonl_enabled:
        return
    try:
        day = datetime.now().strftime("%Y%m%d")
        base = Path(s.workspace_ops_log_dir)
        if not base.is_absolute():
            base = Path(__file__).resolve().parents[4] / base
        folder = base / day
        folder.mkdir(parents=True, exist_ok=True)
        safe_sid = "".join(c if c.isalnum() or c in "-_" else "_" for c in session_id)[
            :64
        ]
        path = folder / f"{safe_sid or 'unknown'}.jsonl"
        record = {
            "ts": datetime.now().isoformat(timespec="seconds"),
            "request_id": request_id,
            "session_id": session_id,
            "user_id": user_id,
            "unit_id": unit_id,
            "op": op,
            "file_id": file_id,
            "step": step,
            "status": status,
            "error_code": error_code,
            "error_detail": (error_detail or "")[:2000] if error_detail else None,
            "model": model,
            "token_in": token_in,
            "token_out": token_out,
            "latency_ms": latency_ms,
            "extra": extra,
        }
        with path.open("a", encoding="utf-8") as f:
            f.write(json.dumps(record, ensure_ascii=False) + "\n")
    except Exception as exc:
        logger.warning("ws_ops jsonl append failed: %s", exc)


class timed_op:
    """上下文管理器：自动记 latency_ms。"""

    def __init__(self, **kwargs: Any):
        self.kwargs = kwargs
        self.t0 = 0.0
        self.status = "ok"
        self.error_code: Optional[str] = None
        self.error_detail: Optional[str] = None

    def fail(self, code: str, detail: str) -> None:
        self.status = "fail"
        self.error_code = code
        self.error_detail = detail

    def __enter__(self) -> "timed_op":
        self.t0 = time.perf_counter()
        return self

    def __exit__(self, exc_type, exc, tb) -> None:
        if exc is not None and self.status == "ok":
            self.status = "fail"
            self.error_code = self.error_code or type(exc).__name__
            self.error_detail = self.error_detail or str(exc)
        ms = int((time.perf_counter() - self.t0) * 1000)
        log_op(
            **self.kwargs,
            status=self.status,
            error_code=self.error_code,
            error_detail=self.error_detail,
            latency_ms=ms,
        )
        # 不吞异常
        return False
