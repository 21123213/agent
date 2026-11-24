"""
会话级 Workspace（与知识库完全分离）。

设计要点
--------
- 存储：本地目录 / Docker 卷（``Settings.workspace_root``），**不用** MinIO/S3。
- 元数据：MySQL ``ws_files``；审计：``ws_ops``（+ 可选 jsonl）。
- 工具：``ws_list`` / ``ws_read`` / ``ws_write``（无 ws_search）。
- 生命周期：TTL + 配额 GC；写出走 staging 准事务，减少孤儿半成品。
"""

from app.agents.workspace.schema_ensure import ensure_workspace_schema

__all__ = ["ensure_workspace_schema"]
