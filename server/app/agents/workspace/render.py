"""
产物渲染：主模型只产出结构化 JSON，本模块负责落盘。

支持：
- ``xlsx``：openpyxl；适合报表/多表
- ``md``：UTF-8 Markdown；适合说明与结论

写出准事务：
1. 写入 ``.tmp/{artifact_id}.ext``
2. 校验成功 → rename 到 ``out/``
3. 失败 → 删除 tmp，记 ws_ops
"""
from __future__ import annotations

import json
import logging
import uuid
from pathlib import Path
from typing import Any

from app.agents.workspace import paths as wsp

logger = logging.getLogger(__name__)


def choose_format(user_query: str, explicit: str | None = None) -> str:
    """
    按用户问题选择 P0 xlsx 或 P1 md。
    explicit 可为 ``xlsx`` / ``md``；无效则启发式。
    """
    if explicit:
        e = explicit.strip().lower().lstrip(".")
        if e in ("xlsx", "xls", "excel", "表格", "报表"):
            return "xlsx"
        if e in ("md", "markdown", "文档", "说明"):
            return "md"
    q = user_query or ""
    keys_xlsx = ("表格", "excel", "xlsx", "报表", "导出表", "多列", "sheet", "汇总表")
    if any(k in q.lower() for k in keys_xlsx) or any(k in q for k in ("表格", "报表", "导出")):
        return "xlsx"
    return "md"


def render_to_staging(
    session_dir: Path,
    *,
    fmt: str,
    payload: dict[str, Any],
    filename_hint: str | None = None,
) -> tuple[Path, str, str]:
    """
    渲染到 ``.tmp``。

    返回 ``(staging_abs, staging_rel, final_filename)``。
    """
    fmt = (fmt or "md").lower().lstrip(".")
    if fmt not in ("xlsx", "md"):
        raise ValueError(f"不支持的写出格式: {fmt}")

    artifact_id = uuid.uuid4().hex[:12]
    title = str(payload.get("title") or filename_hint or "report").strip() or "report"
    safe = wsp.sanitize_filename(title)
    if fmt == "xlsx" and not safe.lower().endswith(".xlsx"):
        final_name = f"{safe}.xlsx"
    elif fmt == "md" and not safe.lower().endswith((".md", ".markdown")):
        final_name = f"{safe}.md"
    else:
        final_name = safe

    rel = wsp.staging_rel(artifact_id, f".{fmt}" if fmt != "md" else ".md")
    staging = wsp.resolve_under_session(session_dir, rel)
    staging.parent.mkdir(parents=True, exist_ok=True)

    if fmt == "xlsx":
        _write_xlsx(staging, payload)
    else:
        _write_md(staging, payload)

    return staging, rel, final_name


def commit_staging(
    session_dir: Path, staging: Path, final_filename: str
) -> tuple[Path, str]:
    """rename 到 out/；返回 (out_abs, out_rel)。"""
    out_rel = wsp.out_rel(final_filename)
    dest = wsp.resolve_under_session(session_dir, out_rel)
    dest.parent.mkdir(parents=True, exist_ok=True)
    if dest.exists():
        # 避免覆盖：加短后缀
        stem, suf = dest.stem, dest.suffix
        dest = dest.with_name(f"{stem}_{uuid.uuid4().hex[:6]}{suf}")
        out_rel = f"out/{dest.name}"
    staging.replace(dest)
    return dest, out_rel


def abort_staging(staging: Path) -> None:
    try:
        if staging.is_file():
            staging.unlink()
    except OSError:
        logger.warning("abort_staging unlink failed: %s", staging)


def _write_md(path: Path, payload: dict[str, Any]) -> None:
    title = str(payload.get("title") or "报告").strip()
    body = str(payload.get("markdown") or payload.get("content") or "").strip()
    notes = str(payload.get("notes") or "").strip()
    parts = [f"# {title}", "", body]
    if notes:
        parts.extend(["", "## 备注", notes])
    # 可选：把 tables 转成 markdown 表
    for t in payload.get("tables") or []:
        if not isinstance(t, dict):
            continue
        name = t.get("name") or "表"
        cols = list(t.get("columns") or [])
        rows = list(t.get("rows") or [])
        parts.append(f"\n## {name}\n")
        if cols:
            parts.append("| " + " | ".join(str(c) for c in cols) + " |")
            parts.append("| " + " | ".join("---" for _ in cols) + " |")
            for row in rows[:500]:
                if isinstance(row, dict):
                    parts.append(
                        "| "
                        + " | ".join(str(row.get(c, "")) for c in cols)
                        + " |"
                    )
                elif isinstance(row, (list, tuple)):
                    parts.append("| " + " | ".join(str(x) for x in row) + " |")
    path.write_text("\n".join(parts).strip() + "\n", encoding="utf-8")


def _write_xlsx(path: Path, payload: dict[str, Any]) -> None:
    from openpyxl import Workbook

    wb = Workbook()
    # 删默认再按 sheets 建，避免空 Sheet
    default = wb.active
    sheets = list(payload.get("sheets") or [])
    if not sheets and payload.get("tables"):
        sheets = payload["tables"]
    if not sheets:
        # 至少一页说明
        default.title = "说明"
        default["A1"] = str(payload.get("title") or "报告")
        default["A2"] = str(payload.get("markdown") or payload.get("notes") or "")
    else:
        wb.remove(default)
        for i, sh in enumerate(sheets):
            if not isinstance(sh, dict):
                continue
            name = str(sh.get("name") or f"Sheet{i+1}")[:31] or f"Sheet{i+1}"
            ws = wb.create_sheet(title=name)
            cols = list(sh.get("columns") or [])
            rows = list(sh.get("rows") or [])
            if cols:
                for c, col in enumerate(cols, start=1):
                    ws.cell(1, c, str(col))
                for r_i, row in enumerate(rows[:5000], start=2):
                    if isinstance(row, dict):
                        for c, col in enumerate(cols, start=1):
                            ws.cell(r_i, c, row.get(col))
                    elif isinstance(row, (list, tuple)):
                        for c, val in enumerate(row, start=1):
                            ws.cell(r_i, c, val)
            else:
                ws["A1"] = json.dumps(sh, ensure_ascii=False)[:2000]
    wb.save(path)
