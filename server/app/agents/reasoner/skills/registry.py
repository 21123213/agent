"""
Skill 注册表：id → 提示词路径 + 工具名列表。

扩展新领域
----------
1. 在 ``server/prompts/reasoner/skills/<id>/SKILL.md`` 写说明书
2. 在本文件 ``SKILL_SPECS`` 加一项
3. 在 ``tools/`` 实现并挂到 ``tool_names``

图拓扑不用改。技能由前端显式选择，经 ``skill_ids`` 传入，不再关键词匹配。
"""
from __future__ import annotations

from dataclasses import dataclass
from pathlib import Path
from typing import Any, Sequence

# prompts 根：server/prompts/reasoner
_PROMPTS_ROOT = Path(__file__).resolve().parents[4] / "prompts" / "reasoner"


@dataclass(frozen=True)
class SkillSpec:
    """单个技能的静态描述。"""

    id: str
    # 相对 _PROMPTS_ROOT 的 SKILL.md 路径
    prompt_relpath: str
    # 该技能额外暴露的工具名（core 工具始终可用，不写在这里）
    tool_names: tuple[str, ...] = ()
    title: str = ""


# travel + rag + askdata + workspace；core 工具不依赖 skill。
# 启用哪些 skill 由请求体 ``skill_ids`` 决定（见 load_context）。
SKILL_SPECS: dict[str, SkillSpec] = {
    "rag": SkillSpec(
        id="rag",
        title="知识库问答",
        prompt_relpath="skills/rag/SKILL.md",
        tool_names=("rag_search",),
    ),
    "travel": SkillSpec(
        id="travel",
        title="旅游规划",
        prompt_relpath="skills/travel/SKILL.md",
        tool_names=(
            "get_weather",
            "get_culture",
            "geocode_places",
            "build_route",
            "search_stay",
            "plan_transport",
        ),
    ),
    "askdata": SkillSpec(
        id="askdata",
        title="智能问数",
        prompt_relpath="skills/askdata/SKILL.md",
        tool_names=(
            "askdata_route",
            "askdata_draft_sql",
            "askdata_probe",
            "askdata_permission_rules",
            "askdata_validate_and_run",
        ),
    ),
    "workspace": SkillSpec(
        id="workspace",
        title="文件工作区",
        prompt_relpath="skills/workspace/SKILL.md",
        tool_names=("ws_list", "ws_read", "ws_write"),
    ),
}


def prompts_root() -> Path:
    return _PROMPTS_ROOT


def list_skill_catalog() -> list[dict[str, Any]]:
    """前端技能选择器目录（稳定顺序）。"""
    return [
        {"id": sid, "title": spec.title or sid}
        for sid, spec in SKILL_SPECS.items()
    ]


def normalize_skill_ids(skill_ids: Sequence[str] | None) -> list[str]:
    """保序去重，且只保留已注册 id。"""
    out: list[str] = []
    for raw in skill_ids or []:
        sid = str(raw or "").strip()
        if sid and sid in SKILL_SPECS and sid not in out:
            out.append(sid)
    return out


def load_skill_markdown(skill_id: str) -> str:
    """读取 SKILL.md 正文（去掉 YAML front matter）。"""
    spec = SKILL_SPECS.get(skill_id)
    if not spec:
        return ""
    path = _PROMPTS_ROOT / spec.prompt_relpath
    if not path.is_file():
        return ""
    text = path.read_text(encoding="utf-8").strip()
    if text.startswith("---"):
        parts = text.split("---", 2)
        if len(parts) >= 3:
            text = parts[2].strip()
    return text


def append_skills_to_system(base_prompt: str, skill_ids: Sequence[str]) -> str:
    """把已启用技能的 Markdown 拼进 system prompt。"""
    chunks = [base_prompt.rstrip()]
    for sid in skill_ids:
        body = load_skill_markdown(sid)
        if not body:
            continue
        title = SKILL_SPECS.get(sid).title if sid in SKILL_SPECS else sid
        chunks.append(f"## 已启用技能：{title or sid}\n\n{body}")
    return "\n\n".join(chunks) + "\n"
