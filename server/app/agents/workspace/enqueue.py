"""抽取任务投递：优先 Celery，broker 不可达则线程内联（对齐 KB enqueue）。"""
from __future__ import annotations

import logging
import threading

logger = logging.getLogger(__name__)


def _inline(file_id: int) -> None:
    from app.agents.workspace.extract import run_extract_for_file_id

    try:
        run_extract_for_file_id(int(file_id))
    except Exception:
        logger.exception("inline workspace extract failed file_id=%s", file_id)


def enqueue_extract(file_id: int) -> str:
    try:
        from app.agents.workspace.tasks import extract_workspace_file_task

        async_result = extract_workspace_file_task.delay(int(file_id))
        return str(async_result.id)
    except Exception as exc:
        logger.warning(
            "celery workspace extract unavailable, inline: %s", exc
        )
        threading.Thread(
            target=_inline, args=(int(file_id),), daemon=True, name=f"ws-ext-{file_id}"
        ).start()
        return "inline"
