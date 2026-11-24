/**
 * 聊天框技能多选。
 * lockedIds 中的技能默认勾选且不可取消（如 Tab1=rag、Tab2=askdata）。
 */
import { useEffect, useMemo, useState } from "react";
import { Checkbox, Space, Typography } from "antd";
import { listSkills, type SkillItem } from "@/api/skills";

const { Text } = Typography;

type Props = {
  value: string[];
  onChange: (ids: string[]) => void;
  /** 不可取消的技能 id */
  lockedIds?: string[];
  disabled?: boolean;
};

export default function SkillPicker({
  value,
  onChange,
  lockedIds = [],
  disabled,
}: Props) {
  const [catalog, setCatalog] = useState<SkillItem[]>([]);
  const locked = useMemo(() => new Set(lockedIds), [lockedIds]);

  useEffect(() => {
    let cancelled = false;
    listSkills()
      .then((items) => {
        if (!cancelled) setCatalog(items);
      })
      .catch(() => {
        if (!cancelled) {
          setCatalog([
            { id: "rag", title: "知识库问答" },
            { id: "travel", title: "旅游规划" },
            { id: "askdata", title: "智能问数" },
            { id: "workspace", title: "文件工作区" },
          ]);
        }
      });
    return () => {
      cancelled = true;
    };
  }, []);

  const handleChange = (id: string, checked: boolean) => {
    if (locked.has(id) && !checked) return;
    if (checked) {
      if (!value.includes(id)) onChange([...value, id]);
    } else {
      onChange(value.filter((x) => x !== id));
    }
  };

  if (!catalog.length) return null;

  return (
    <div style={{ marginBottom: 8 }}>
      <Text type="secondary" style={{ fontSize: 12, marginRight: 8 }}>
        技能
      </Text>
      <Space size={[12, 4]} wrap>
        {catalog.map((s) => {
          const isLocked = locked.has(s.id);
          const checked = value.includes(s.id);
          return (
            <Checkbox
              key={s.id}
              checked={checked}
              disabled={disabled || (isLocked && checked)}
              onChange={(e) => handleChange(s.id, e.target.checked)}
            >
              {s.title || s.id}
              {isLocked ? (
                <Text type="secondary" style={{ fontSize: 11, marginLeft: 4 }}>
                  (默认)
                </Text>
              ) : null}
            </Checkbox>
          );
        })}
      </Space>
    </div>
  );
}
