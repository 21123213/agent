"""
会话附件文本抽取（不入向量库）。

支持：pdf / docx / xlsx / xls / txt / md / csv。
结果写入会话目录 ``.extract/``，元数据记 ``extract_rel_path``。

复用 KB 的 Unstructured 解析路径处理 pdf/docx；表格用 openpyxl（xlsx）/
可选 xlrd（xls）。失败写入 extract_error，不抛到 API 表面崩溃。
"""
from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from app.agents.rag.memory.session_memory import estimate_tokens
from app.agents.workspace import paths as wsp
from app.agents.workspace.ops_log import timed_op
from app.infra import workspace_repo

logger = logging.getLogger(__name__)


def extract_file_to_text(abs_path: Path, file_type: str) -> str:
    """按扩展名抽取纯文本；失败抛异常由调用方记日志。"""
    ext = (file_type or abs_path.suffix or "").lower()
    if not ext.startswith("."):
        ext = f".{ext}" if ext else abs_path.suffix.lower()

    if ext in (".txt", ".md", ".markdown", ".csv"):
        return abs_path.read_text(encoding="utf-8", errors="ignore")

    if ext == ".pdf" or ext == ".docx":
        from app.agents.rag.pipeline import parse as parse_mod

        _raw, element_dicts = parse_mod.parse_document(str(abs_path))
        parts = [str(e.get("text") or "").strip() for e in element_dicts]
        return "\n\n".join(p for p in parts if p)

    if ext == ".xlsx":
        return _extract_xlsx(abs_path)

    if ext == ".xls":
        return _extract_xls(abs_path)

    raise ValueError(f"不支持的抽取类型: {ext}")


def _extract_xlsx(path: Path) -> str:
    from openpyxl import load_workbook

    wb = load_workbook(path, read_only=True, data_only=True)
    chunks: list[str] = []
    for sheet in wb.worksheets:
        chunks.append(f"## Sheet: {sheet.title}")
        rows_out: list[str] = []
        for i, row in enumerate(sheet.iter_rows(values_only=True)):
            if i > 5000:
                rows_out.append("…(行数截断，超过 5000)")
                break
            cells = ["" if c is None else str(c) for c in row]
            if any(cells):
                rows_out.append("\t".join(cells))
        chunks.append("\n".join(rows_out))
    wb.close()
    return "\n\n".join(chunks)


def _extract_xls(path: Path) -> str:
    """旧版 .xls；无 xlrd 时给出明确错误。"""
    try:
        import xlrd  # type: ignore
    except ImportError as exc:
        raise RuntimeError(
            "未安装 xlrd，无法解析 .xls；请另存为 .xlsx 后重传"
        ) from exc
    book = xlrd.open_workbook(str(path))
    chunks: list[str] = []
    for sheet in book.sheets():
        chunks.append(f"## Sheet: {sheet.name}")
        rows_out: list[str] = []
        for r in range(min(sheet.nrows, 5001)):
            if r == 5000:
                rows_out.append("…(行数截断，超过 5000)")
                break
            vals = [str(sheet.cell_value(r, c)) for c in range(sheet.ncols)]
            if any(vals):
                rows_out.append("\t".join(vals))
        chunks.append("\n".join(rows_out))
    return "\n\n".join(chunks)


def run_extract_for_file_id(file_id: int) -> dict[str, Any]:
    """
    Celery / 内联共用入口：读原件 → 写 .extract → 更新元数据。
    """
    meta = workspace_repo.get_by_id(file_id)
    if not meta:
        return {"ok": False, "error": "file not found"}

    session_id = str(meta["session_id"])
    unit_id = int(meta["unit_id"])
    user_id = int(meta["user_id"])
    with timed_op(
        session_id=session_id,
        user_id=user_id,
        unit_id=unit_id,
        op="extract",
        file_id=int(file_id),
        step="extract_text",
        model="none",
    ) as timer:
        try:
            workspace_repo.update_extract(
                file_id, extract_status="pending", status="extracting"
            )
            root = wsp.session_root(unit_id, user_id, session_id)
            src = wsp.resolve_under_session(root, str(meta["rel_path"]))
            if not src.is_file():
                raise FileNotFoundError(f"原件缺失: {meta['rel_path']}")

            text = extract_file_to_text(src, str(meta.get("file_type") or src.suffix))
            if not (text or "").strip():
                raise ValueError("抽取结果为空（可能是扫描件或加密文档）")

            rel = meta.get("extract_rel_path") or wsp.extract_rel_for(
                file_id, str(meta.get("original_filename") or "doc")
            )
            dest = wsp.resolve_under_session(root, rel)
            dest.parent.mkdir(parents=True, exist_ok=True)
            dest.write_text(text, encoding="utf-8")
            tokens = estimate_tokens(text)
            workspace_repo.update_extract(
                file_id,
                extract_status="ready",
                extract_rel_path=rel,
                extract_error=None,
                token_estimate=tokens,
                status="ready",
            )
            timer.kwargs["extra"] = {"token_estimate": tokens, "chars": len(text)}
            return {"ok": True, "file_id": file_id, "tokens": tokens, "extract_rel": rel}
        except Exception as exc:
            logger.exception("workspace extract failed file_id=%s", file_id)
            timer.fail(type(exc).__name__, str(exc))
            workspace_repo.update_extract(
                file_id,
                extract_status="failed",
                extract_error=str(exc)[:2000],
                status="failed",
            )
            return {"ok": False, "file_id": file_id, "error": str(exc)}
