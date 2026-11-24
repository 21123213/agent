/**
 * 推理 Agent 工作区：模式切换、会话、聊天、缺参续跑。
 * 无运行日志面板（观测看 LangSmith / Jaeger）。
 */
import { useEffect, useRef, useState } from "react";
import {
  Button,
  Input,
  List,
  Segmented,
  Space,
  Typography,
  Upload,
  Tag,
  message,
  Empty,
} from "antd";
import {
  ClearOutlined,
  PlusOutlined,
  SendOutlined,
  UploadOutlined,
} from "@ant-design/icons";
import type { UploadProps } from "antd";
import ChatMarkdown from "@/components/ChatMarkdown";
import SkillPicker from "@/components/SkillPicker";
import { formatAgentPhase } from "@/utils/agentPhase";
import { getUserInfo } from "@/utils/auth";
import { userFacingError } from "@/utils/userError";
import {
  clearStoredReasonerSessionId,
  createReasonerSession,
  deleteReasonerSession,
  getReasonerHistory,
  getStoredReasonerMode,
  getStoredReasonerSessionId,
  listReasonerSessions,
  saveReasonerMode,
  saveReasonerSessionId,
  streamReasonerChat,
  type ReasonerMode,
  type ReasonerSession,
} from "@/api/reasoner";
import {
  listWorkspaceFiles,
  uploadWorkspaceFiles,
  deleteWorkspaceFile,
  downloadWorkspaceFile,
  type WorkspaceFile,
} from "@/api/workspace";

const { Text, Title, Paragraph } = Typography;
const { TextArea } = Input;

interface BubbleAttachment {
  id: number;
  original_filename: string;
}

interface Bubble {
  role: "user" | "assistant" | "system";
  content: string;
  progress?: string;
  streaming?: boolean;
  attachments?: BubbleAttachment[];
}

export default function TabAgent() {
  const user = getUserInfo();
  const userId = user?.id ?? "anon";

  const [mode, setMode] = useState<ReasonerMode>(() => getStoredReasonerMode());
  const [sessions, setSessions] = useState<ReasonerSession[]>([]);
  const [sessionId, setSessionId] = useState(
    () => getStoredReasonerSessionId(userId)
  );
  const [messages, setMessages] = useState<Bubble[]>([]);
  const [input, setInput] = useState("");
  const [sending, setSending] = useState(false);
  const [waitingUser, setWaitingUser] = useState(false);
  const [phase, setPhase] = useState<string | null>(null);
  const [phaseTools, setPhaseTools] = useState<string[]>([]);
  /** 本轮启用的技能；勾选「文件工作区」后可上传会话附件 */
  const [skillIds, setSkillIds] = useState<string[]>(["workspace"]);
  const [wsFiles, setWsFiles] = useState<WorkspaceFile[]>([]);
  const [uploading, setUploading] = useState(false);
  const endRef = useRef<HTMLDivElement>(null);
  const abortRef = useRef<AbortController | null>(null);

  const reloadWsFiles = async (sid: string) => {
    if (!sid || !skillIds.includes("workspace")) {
      setWsFiles([]);
      return [] as WorkspaceFile[];
    }
    try {
      // 仅本轮待发送暂存；已绑定历史走气泡 chips
      const res = await listWorkspaceFiles(sid, "pending");
      setWsFiles(res.files || []);
      return res.files || [];
    } catch {
      setWsFiles([]);
      return [] as WorkspaceFile[];
    }
  };

  /** docx 抽取常超 6s；未完成则继续刷。 */
  const pollWsUntilSettled = async (sid: string) => {
    await waitWsExtractReady(sid, 90_000);
  };

  const waitWsExtractReady = async (sid: string, maxMs = 120_000) => {
    const t0 = Date.now();
    while (Date.now() - t0 < maxMs) {
      const files = await reloadWsFiles(sid);
      const busy = (files || []).some(
        (f) =>
          f.kind !== "out" &&
          f.extract_status !== "ready" &&
          f.extract_status !== "failed" &&
          f.extract_status !== "skipped"
      );
      if (!busy) return true;
      await new Promise((r) => window.setTimeout(r, 1500));
    }
    return false;
  };

  const reloadSessions = async () => {
    try {
      const rows = await listReasonerSessions();
      setSessions(rows || []);
    } catch {
      /* interceptor 已提示 */
    }
  };

  const loadHistory = async (sid: string) => {
    if (!sid) {
      setMessages([]);
      return;
    }
    try {
      const hist = await getReasonerHistory(sid);
      setMessages(
        (hist.messages || []).map((m) => {
          const meta = m.metadata || {};
          const rawAtt =
            (meta.attachments as BubbleAttachment[] | undefined) ||
            ((meta.attachment_ids as number[] | undefined) || []).map((id) => ({
              id,
              original_filename: `附件 #${id}`,
            }));
          return {
            role: (m.role as Bubble["role"]) || "assistant",
            content: m.content || "",
            attachments: m.role === "user" ? rawAtt : undefined,
          };
        })
      );
    } catch {
      setMessages([]);
    }
  };

  useEffect(() => {
    reloadSessions();
  }, []);

  useEffect(() => {
    if (sessionId) {
      saveReasonerSessionId(userId, sessionId);
      loadHistory(sessionId);
      reloadWsFiles(sessionId);
    }
  }, [sessionId, skillIds.join(",")]);

  useEffect(() => {
    endRef.current?.scrollIntoView({ behavior: "smooth" });
  }, [messages]);

  const handleNewSession = async () => {
    try {
      const s = await createReasonerSession("推理会话");
      setSessionId(s.session_id);
      setWaitingUser(false);
      await reloadSessions();
      await loadHistory(s.session_id);
      message.success("已新建会话");
    } catch {
      /* */
    }
  };

  const handleUploadWs: UploadProps["customRequest"] = async (options) => {
    const { file, onSuccess, onError } = options;
    if (!sessionId) {
      message.warning("请先新建或选择会话");
      onError?.(new Error("no session") as any);
      return;
    }
    setUploading(true);
    try {
      const raw = file as File;
      const res = await uploadWorkspaceFiles(sessionId, [raw]);
      const item = res.items?.[0];
      if (item && !item.ok) {
        message.error(item.error || "上传失败");
        onError?.(new Error(item.error || "upload failed") as any);
      } else {
        message.success(`已上传：${raw.name}（抽取中）`);
        onSuccess?.(res);
        await reloadWsFiles(sessionId);
        void pollWsUntilSettled(sessionId);
      }
    } catch (e) {
      onError?.(e as any);
    } finally {
      setUploading(false);
    }
  };

  const uploadProps: UploadProps = {
    multiple: true,
    showUploadList: false,
    accept: ".pdf,.docx,.xlsx,.xls,.txt,.md,.csv,.markdown",
    customRequest: handleUploadWs,
  };

  const handleRemoveWsFile = async (fileId: number) => {
    if (!sessionId) return;
    try {
      await deleteWorkspaceFile(sessionId, fileId);
      setWsFiles((prev) => prev.filter((f) => f.id !== fileId));
    } catch {
      /* interceptor */
    }
  };

  const handleDeleteSession = async () => {
    if (!sessionId) return;
    try {
      await deleteReasonerSession(sessionId);
      clearStoredReasonerSessionId(userId);
      setSessionId("");
      setMessages([]);
      setWsFiles([]);
      setWaitingUser(false);
      await reloadSessions();
      message.success("已删除会话");
    } catch {
      /* */
    }
  };

  const handleSend = async () => {
    const text = input.trim();
    if (!text || sending) return;

    const turnAttachments: BubbleAttachment[] = wsFiles.map((f) => ({
      id: f.id,
      original_filename: f.original_filename,
    }));
    const attachmentIds = turnAttachments.map((a) => a.id);
    const needExtractWait =
      skillIds.includes("workspace") &&
      !!sessionId &&
      wsFiles.some(
        (f) =>
          f.kind !== "out" &&
          f.extract_status !== "ready" &&
          f.extract_status !== "failed" &&
          f.extract_status !== "skipped"
      );

    setSending(true);
    setInput("");
    setPhase(needExtractWait ? "waiting_extract" : "preparing");
    setPhaseTools([]);

    if (needExtractWait && sessionId) {
      await waitWsExtractReady(sessionId, 120_000);
    }

    // 展示用户气泡（本轮附件 chips）
    setMessages((prev) => [
      ...prev,
      {
        role: "user",
        content: text,
        attachments: turnAttachments.length ? turnAttachments : undefined,
      },
    ]);
    setWsFiles([]);
    setPhase("preparing");

    let assistantAcc = "";
    // 注意：不要闭包依赖 React 的 sending（调用时仍是旧值 false），否则会不断 append 新气泡。
    const pushAssistant = (chunk: string, replace = false) => {
      assistantAcc = replace ? chunk : assistantAcc + chunk;
      setMessages((prev) => {
        const copy = [...prev];
        const last = copy[copy.length - 1];
        if (last?.role === "assistant") {
          copy[copy.length - 1] = {
            role: "assistant",
            content: assistantAcc,
            streaming: false,
          };
          return copy;
        }
        return [
          ...copy,
          { role: "assistant", content: assistantAcc, streaming: false },
        ];
      });
    };

    const ac = new AbortController();
    abortRef.current = ac;

    try {
      // 先占位一条助手消息（空内容 + streaming，气泡内显示阶段文案）
      setMessages((prev) => [
        ...prev,
        { role: "assistant", content: "", streaming: true },
      ]);

      let activeSid = sessionId || "";

      await streamReasonerChat(
        {
          query: text,
          session_id: sessionId || undefined,
          mode,
          skill_ids: skillIds,
          attachment_ids:
            !waitingUser && attachmentIds.length
              ? attachmentIds
              : undefined,
          resume: waitingUser
            ? { resume_token: sessionId, answers: text }
            : undefined,
        },
        (event, data) => {
          if (event === "meta" && data.session_id) {
            const sid = String(data.session_id);
            activeSid = sid;
            setSessionId(sid);
            saveReasonerSessionId(userId, sid);
          }
          if (event === "status" && data.phase) {
            setPhase(String(data.phase));
            const tools = Array.isArray(data.tools)
              ? (data.tools as unknown[]).map(String)
              : [];
            setPhaseTools(tools);
          }
          if (event === "progress" && data.text) {
            const piece = String(data.text).trim();
            if (piece) {
              setMessages((prev) => {
                const copy = [...prev];
                const last = copy[copy.length - 1];
                if (last?.role === "assistant" && last.streaming) {
                  copy[copy.length - 1] = {
                    ...last,
                    progress: last.progress
                      ? `${last.progress}\n\n${piece}`
                      : piece,
                  };
                }
                return copy;
              });
            }
          }
          if (event === "delta" && data.content) {
            pushAssistant(String(data.content), true);
          }
          if (event === "needs_input") {
            setWaitingUser(true);
            const prompt =
              (data.prompt as string) ||
              "请补充必要信息后发送。";
            pushAssistant(prompt, true);
            message.info("需要你补充必要信息");
          }
          if (event === "done") {
            if (data.status === "ok") {
              setWaitingUser(false);
              // 后端 delta 与 done.answer 可能同文；push 会更新同一条气泡，不会再 append
              if (data.answer) pushAssistant(String(data.answer), true);
            }
            if (data.status === "needs_input") {
              setWaitingUser(true);
            }
            reloadSessions();
            if (activeSid) void reloadWsFiles(activeSid);
          }
          if (event === "error") {
            const shown = userFacingError(data.message || "推理失败");
            message.error(shown);
            pushAssistant(shown, true);
            setWaitingUser(false);
          }
        },
        ac.signal
      );
    } catch (e: unknown) {
      if ((e as Error)?.name !== "AbortError") {
        message.error((e as Error)?.message || "请求失败");
      }
    } finally {
      setSending(false);
      setPhase(null);
      setPhaseTools([]);
      setMessages((prev) => {
        const copy = [...prev];
        const last = copy[copy.length - 1];
        if (last?.role === "assistant" && last.streaming) {
          copy[copy.length - 1] = {
            ...last,
            content: last.content || "（无回复）",
            streaming: false,
          };
        }
        return copy;
      });
      abortRef.current = null;
    }
  };

  return (
    <div
      style={{
        height: "100%",
        display: "flex",
        gap: 16,
        background: "#fff",
        borderRadius: 12,
        padding: 16,
        boxShadow: "0 1px 4px rgba(0,0,0,0.04)",
      }}
    >
      {/* 左侧会话列表 */}
      <div
        style={{
          width: 220,
          borderRight: "1px solid #f0f0f0",
          paddingRight: 12,
          display: "flex",
          flexDirection: "column",
        }}
      >
        <Space style={{ marginBottom: 8 }}>
          <Button
            type="primary"
            size="small"
            icon={<PlusOutlined />}
            onClick={handleNewSession}
          >
            新建
          </Button>
          <Button
            size="small"
            danger
            icon={<ClearOutlined />}
            disabled={!sessionId}
            onClick={handleDeleteSession}
          >
            删除
          </Button>
        </Space>
        <List
          size="small"
          dataSource={sessions}
          locale={{ emptyText: <Empty description="暂无会话" /> }}
          renderItem={(item) => (
            <List.Item
              style={{
                cursor: "pointer",
                background:
                  item.session_id === sessionId ? "#f0faf7" : undefined,
                padding: "8px 8px",
                borderRadius: 6,
              }}
              onClick={() => {
                setSessionId(item.session_id);
                setWaitingUser(false);
              }}
            >
              <Text ellipsis style={{ maxWidth: 180 }}>
                {item.title || item.session_id.slice(0, 8)}
              </Text>
            </List.Item>
          )}
        />
      </div>

      {/* 右侧对话 */}
      <div style={{ flex: 1, display: "flex", flexDirection: "column", minWidth: 0 }}>
        <div
          style={{
            display: "flex",
            justifyContent: "space-between",
            alignItems: "center",
            marginBottom: 8,
          }}
        >
          <Title level={4} style={{ margin: 0 }}>
            推理 Agent
          </Title>
          <Segmented
            value={mode}
            disabled={sending}
            options={[
              { label: "ReAct", value: "react" },
              { label: "Plan-Execute", value: "plan_execute" },
            ]}
            onChange={(v) => {
              const next = v === "plan_execute" ? "plan_execute" : "react";
              setMode(next);
              saveReasonerMode(next);
            }}
          />
        </div>
        {(phase || waitingUser) && (
          <Text type="secondary" style={{ fontSize: 12, marginBottom: 4 }}>
            {phase ? `阶段：${formatAgentPhase(phase, phaseTools)}` : ""}
            {waitingUser ? " · 等待你补充" : ""}
          </Text>
        )}

        <div
          style={{
            flex: 1,
            overflow: "auto",
            padding: "8px 4px",
            background: "#fafafa",
            borderRadius: 8,
            marginBottom: 12,
          }}
        >
          {messages.length === 0 && (
            <Paragraph type="secondary" style={{ padding: 16 }}>
              选择或新建会话后开始。需要你提供的必要信息时，会在对话里提示，直接回复即可续跑。
            </Paragraph>
          )}
          {messages.map((m, i) => (
            <div
              key={i}
              style={{
                display: "flex",
                justifyContent: m.role === "user" ? "flex-end" : "flex-start",
                marginBottom: 10,
              }}
            >
              <div
                style={{
                  maxWidth: "75%",
                  padding: "8px 12px",
                  borderRadius: 10,
                  background: m.role === "user" ? "#1a6b5c" : "#fff",
                  color: m.role === "user" ? "#fff" : "#222",
                  border: m.role === "user" ? "none" : "1px solid #eee",
                  wordBreak: "break-word",
                }}
              >
                {m.role === "assistant" ? (
                  m.streaming && !m.content ? (
                    <div>
                      <Text type="secondary" style={{ fontSize: 12 }}>
                        {formatAgentPhase(phase, phaseTools) || "处理中"}…
                      </Text>
                      {m.progress ? (
                        <div
                          style={{
                            marginTop: 8,
                            whiteSpace: "pre-wrap",
                            color: "#595959",
                            fontSize: 13,
                            lineHeight: 1.55,
                          }}
                        >
                          {m.progress}
                        </div>
                      ) : null}
                    </div>
                  ) : (
                    <ChatMarkdown content={m.content} />
                  )
                ) : (
                  <>
                    {m.attachments && m.attachments.length > 0 ? (
                      <div style={{ marginBottom: 6 }}>
                        {m.attachments.map((a) => (
                          <Tag
                            key={a.id}
                            color="cyan"
                            style={{
                              marginBottom: 4,
                              cursor: sessionId ? "pointer" : "default",
                            }}
                            onClick={() => {
                              if (!sessionId) return;
                              void downloadWorkspaceFile(
                                sessionId,
                                a.id,
                                a.original_filename
                              );
                            }}
                          >
                            {a.original_filename}
                          </Tag>
                        ))}
                      </div>
                    ) : null}
                    <span style={{ whiteSpace: "pre-wrap" }}>{m.content}</span>
                  </>
                )}
              </div>
            </div>
          ))}
          <div ref={endRef} />
        </div>

        <SkillPicker
          value={skillIds}
          onChange={setSkillIds}
          disabled={sending}
        />

        {skillIds.includes("workspace") && sessionId ? (
          <div style={{ marginBottom: 8 }}>
            <Space wrap size={[8, 8]}>
              <Upload {...uploadProps} disabled={uploading || sending}>
                <Button
                  icon={<UploadOutlined />}
                  loading={uploading}
                  disabled={!sessionId}
                >
                  本轮附件
                </Button>
              </Upload>
              <Text type="secondary" style={{ fontSize: 12 }}>
                随本条消息发送；未发送的暂存可删。pdf/docx/xlsx 等
              </Text>
            </Space>
            {wsFiles.length > 0 ? (
              <div style={{ marginTop: 6 }}>
                {wsFiles.map((f) => (
                  <Tag
                    key={f.id}
                    closable={!sending}
                    onClose={(e) => {
                      e.preventDefault();
                      void handleRemoveWsFile(f.id);
                    }}
                    color={
                      f.extract_status === "ready"
                        ? "success"
                        : f.extract_status === "failed"
                          ? "error"
                          : "processing"
                    }
                    style={{ marginBottom: 4, cursor: "pointer" }}
                    title="点击下载"
                    onClick={() => {
                      if (!sessionId) return;
                      void downloadWorkspaceFile(
                        sessionId,
                        f.id,
                        f.original_filename
                      );
                    }}
                  >
                    {f.original_filename}
                    {f.kind === "out" ? " (产物)" : ""}
                    {f.extract_status && f.kind !== "out"
                      ? ` · ${f.extract_status}`
                      : ""}
                  </Tag>
                ))}
              </div>
            ) : null}
          </div>
        ) : null}

        <Space.Compact style={{ width: "100%" }}>
          <TextArea
            value={input}
            onChange={(e) => setInput(e.target.value)}
            placeholder={
              waitingUser
                ? "补充必要信息…"
                : skillIds.includes("workspace")
                  ? "先上传本轮附件再提问，或让我生成 xlsx/md…"
                  : "输入问题，可让我用工具计算/查时间…"
            }
            autoSize={{ minRows: 2, maxRows: 4 }}
            onPressEnter={(e) => {
              if (!e.shiftKey) {
                e.preventDefault();
                handleSend();
              }
            }}
            disabled={sending}
          />
          <Button
            type="primary"
            icon={<SendOutlined />}
            loading={sending}
            onClick={handleSend}
            style={{ height: "auto" }}
          >
            发送
          </Button>
        </Space.Compact>
      </div>
    </div>
  );
}
