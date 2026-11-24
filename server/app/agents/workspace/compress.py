"""
按文件类型压缩抽取文本（FAST 小模型）。

规则（一期仅三类）：
1. PDF/DOCX 叙述文 — 大纲 + 关键事实/数字/专名 + 与 query 相关段
2. XLSX/XLS 表 — schema、行数、关键样例行，保留列名
3. MD/TXT — 小文件不压；大则按标题/段落摘要

压缩对话**不进**短记忆；仅通过 ``ops_log`` 审计。
"""
from __future__ import annotations

import logging
from typing import Optional

from langchain_core.messages import HumanMessage, SystemMessage

from app.agents.rag.memory.session_memory import estimate_tokens
from app.common.llm_client import Purpose, invoke_chat
from app.settings import get_settings

logger = logging.getLogger(__name__)

_COMPRESS_TIMEOUT = 45.0


def needs_compress(text: str, threshold: int | None = None) -> bool:
    th = int(
        threshold
        if threshold is not None
        else get_settings().workspace_read_compress_token_threshold
    )
    return estimate_tokens(text or "") > max(500, th)


def _rule_for_ext(ext: str) -> str:
    e = (ext or "").lower()
    if not e.startswith("."):
        e = f".{e}"
    if e in (".pdf", ".docx"):
        return (
            "类型=叙述文档(PDF/DOCX)。保留：章节大纲、条款编号、金额/日期/专有名词、"
            "与用户问题相关的原文短摘。删除寒暄与重复段落。禁止编造文档中没有的条款。"
        )
    if e in (".xlsx", ".xls", ".csv"):
        return (
            "类型=表格。保留：每个 Sheet 名、全部列名、行数估计、2～5 行代表性样例、"
            "明显合计/异常空值说明。禁止编造单元格数值。"
        )
    # md / txt / markdown
    return (
        "类型=纯文本/Markdown。保留标题层级与关键段落；删重复。不要改变专有名词拼写。"
    )


def compress_extract(
    *,
    text: str,
    file_type: str,
    user_query: str = "",
    char_budget: int | None = None,
) -> tuple[str, dict]:
    """
    返回 (压缩文本, 元信息 token_in/out)。

    若未超阈值，原样返回且 ``skipped=True``。
    """
    s = get_settings()
    th = int(s.workspace_read_compress_token_threshold)
    tok_in = estimate_tokens(text or "")
    if tok_in <= th:
        return text, {"skipped": True, "token_in": tok_in, "token_out": tok_in}

    budget = int(char_budget or max(800, th * 2))
    system = SystemMessage(
        content=(
            "你是文件内容压缩助手。只输出压缩后的正文，不要前言后语。\n"
            + _rule_for_ext(file_type)
        )
    )
    human = HumanMessage(
        content=(
            f"用户问题（用于相关性取舍，可为空）：{(user_query or '')[:500]}\n"
            f"请将下列抽取文本压缩到约 {budget} 字以内：\n\n{(text or '')[:120000]}"
        )
    )
    try:
        out = invoke_chat(
            [system, human],
            purpose=Purpose.FAST,
            temperature=0.1,
            reason="workspace_compress",
            timeout=_COMPRESS_TIMEOUT,
        ).strip()
        if not out:
            raise ValueError("empty compress")
        tok_out = estimate_tokens(out)
        return out, {
            "skipped": False,
            "token_in": tok_in,
            "token_out": tok_out,
            "model": "fast",
        }
    except Exception as exc:
        logger.warning("workspace compress failed, hard truncate: %s", exc)
        # 失败则硬截断，保证工具仍能返回可控长度
        approx_chars = max(500, th * 2)
        cut = (text or "")[:approx_chars] + "\n…(压缩失败，已截断)"
        return cut, {
            "skipped": False,
            "token_in": tok_in,
            "token_out": estimate_tokens(cut),
            "error": str(exc),
            "model": "none",
        }
