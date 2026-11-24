"""启动时确保 ws_files / ws_ops 存在（便于开发机未手动跑 SQL）。"""
from __future__ import annotations

import logging

from app.infra.db import execute, fetch_one

logger = logging.getLogger(__name__)

_WS_FILES = """
CREATE TABLE IF NOT EXISTS ws_files (
  id              BIGINT PRIMARY KEY AUTO_INCREMENT,
  unit_id         INT NOT NULL,
  user_id         INT NOT NULL,
  session_id      VARCHAR(64) NOT NULL,
  kind            VARCHAR(16) NOT NULL,
  original_filename VARCHAR(512) NOT NULL,
  stored_name     VARCHAR(512) NOT NULL,
  rel_path        VARCHAR(1024) NOT NULL,
  mime_type       VARCHAR(128) NULL,
  file_type       VARCHAR(32) NULL,
  size_bytes      BIGINT NOT NULL DEFAULT 0,
  status          VARCHAR(32) NOT NULL DEFAULT 'uploaded',
  extract_status  VARCHAR(32) NULL,
  extract_error   TEXT NULL,
  extract_rel_path VARCHAR(1024) NULL,
  token_estimate  INT NULL,
  bound_request_id VARCHAR(64) NULL,
  message_id      BIGINT NULL,
  expires_at      DATETIME NOT NULL,
  created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  updated_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP ON UPDATE CURRENT_TIMESTAMP,
  deleted_at      DATETIME NULL,
  INDEX idx_ws_session (session_id, status),
  INDEX idx_ws_user (user_id, unit_id),
  INDEX idx_ws_expires (expires_at),
  INDEX idx_ws_bound_req (session_id, bound_request_id),
  INDEX idx_ws_message (session_id, message_id)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""

_WS_OPS = """
CREATE TABLE IF NOT EXISTS ws_ops (
  id              BIGINT PRIMARY KEY AUTO_INCREMENT,
  request_id      VARCHAR(64) NULL,
  session_id      VARCHAR(64) NOT NULL,
  user_id         INT NOT NULL,
  unit_id         INT NOT NULL,
  op              VARCHAR(32) NOT NULL,
  file_id         BIGINT NULL,
  step            VARCHAR(64) NULL,
  status          VARCHAR(16) NOT NULL,
  error_code      VARCHAR(64) NULL,
  error_detail    TEXT NULL,
  model           VARCHAR(32) NULL,
  token_in        INT NULL,
  token_out       INT NULL,
  latency_ms      INT NULL,
  extra_json      JSON NULL,
  created_at      DATETIME NOT NULL DEFAULT CURRENT_TIMESTAMP,
  INDEX idx_ws_ops_session (session_id, created_at)
) ENGINE=InnoDB DEFAULT CHARSET=utf8mb4
"""


def _column_exists(table: str, column: str) -> bool:
    row = fetch_one(
        "SELECT COUNT(*) AS c FROM information_schema.COLUMNS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND COLUMN_NAME = %s",
        (table, column),
    )
    return int((row or {}).get("c") or 0) > 0


def _index_exists(table: str, index_name: str) -> bool:
    row = fetch_one(
        "SELECT COUNT(*) AS c FROM information_schema.STATISTICS "
        "WHERE TABLE_SCHEMA = DATABASE() AND TABLE_NAME = %s AND INDEX_NAME = %s",
        (table, index_name),
    )
    return int((row or {}).get("c") or 0) > 0


def _migrate_turn_binding_columns() -> None:
    """旧表补齐本轮绑定列；随后软删历史未绑定文件（产品：不保留会话池孤儿）。"""
    if not _column_exists("ws_files", "bound_request_id"):
        execute(
            "ALTER TABLE ws_files ADD COLUMN bound_request_id VARCHAR(64) NULL "
            "AFTER token_estimate"
        )
        logger.info("ws_files.bound_request_id added")
    if not _column_exists("ws_files", "message_id"):
        execute(
            "ALTER TABLE ws_files ADD COLUMN message_id BIGINT NULL "
            "AFTER bound_request_id"
        )
        logger.info("ws_files.message_id added")
    if not _index_exists("ws_files", "idx_ws_bound_req"):
        execute(
            "ALTER TABLE ws_files ADD INDEX idx_ws_bound_req "
            "(session_id, bound_request_id)"
        )
    if not _index_exists("ws_files", "idx_ws_message"):
        execute(
            "ALTER TABLE ws_files ADD INDEX idx_ws_message (session_id, message_id)"
        )

    # 一期+二期：未绑定文件全部软删（磁盘仍可由 TTL/GC 清）
    n = int(
        execute(
            "UPDATE ws_files SET status='deleted', deleted_at=NOW() "
            "WHERE deleted_at IS NULL AND status <> 'deleted' "
            "AND (bound_request_id IS NULL OR bound_request_id = '') "
            "AND message_id IS NULL"
        )
        or 0
    )
    if n:
        logger.info("workspace purged unbound legacy files count=%s", n)


def ensure_workspace_schema() -> None:
    """幂等建表 + 列迁移；失败只打日志，不阻断启动。"""
    try:
        execute(_WS_FILES)
        execute(_WS_OPS)
        _migrate_turn_binding_columns()
        logger.info("workspace schema ensured (ws_files, ws_ops)")
    except Exception as exc:
        logger.warning("ensure_workspace_schema failed: %s", exc)
