"""Celery：会话附件抽取。"""
from __future__ import annotations

import logging

from app.celery_app import celery_app

logger = logging.getLogger(__name__)


@celery_app.task(
    name="agents.workspace.extract_file",
    bind=True,
    max_retries=1,
)
def extract_workspace_file_task(self, file_id: int):
    from app.agents.workspace.extract import run_extract_for_file_id

    try:
        return run_extract_for_file_id(int(file_id))
    except Exception as exc:
        logger.exception("celery workspace extract file_id=%s", file_id)
        raise self.retry(exc=exc, countdown=5)
