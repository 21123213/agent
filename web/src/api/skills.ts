/**
 * 技能目录：GET /api/reasoner/skills
 */
import request from "@/utils/request";

export type SkillItem = {
  id: string;
  title: string;
};

export const listSkills = () =>
  request.get<any, SkillItem[]>("/api/reasoner/skills");
