/**
 * 会话 Workspace API（与知识库 /api/files 分离）。
 */
import { message } from "antd";
import request from "@/utils/request";

export type WorkspaceFile = {
  id: number;
  kind: string;
  original_filename: string;
  rel_path: string;
  file_type?: string;
  size_bytes?: number;
  status?: string;
  extract_status?: string;
  token_estimate?: number;
  expires_at?: string;
  bound_request_id?: string | null;
  message_id?: number | null;
};

export type WorkspaceListScope = "pending" | "session" | "all" | "turn";

export type WorkspaceUploadItem = {
  id?: number;
  original_filename: string;
  ok: boolean;
  error?: string;
  extract_status?: string;
  rel_path?: string;
  size_bytes?: number;
};

export const listWorkspaceFiles = (
  sessionId: string,
  scope: WorkspaceListScope = "pending"
) =>
  request.get<any, { session_id: string; files: WorkspaceFile[] }>(
    `/api/workspace/sessions/${sessionId}/files`,
    { params: { scope } }
  );

/** 发送前异步等到本轮暂存抽取结束（ready/failed）；超时返回 false，不抛错 */
export async function waitPendingExtractReady(
  sessionId: string,
  opts?: { maxMs?: number; intervalMs?: number; signal?: AbortSignal }
): Promise<boolean> {
  const maxMs = opts?.maxMs ?? 120_000;
  const intervalMs = opts?.intervalMs ?? 1500;
  const t0 = Date.now();
  while (Date.now() - t0 < maxMs) {
    if (opts?.signal?.aborted) return false;
    const res = await listWorkspaceFiles(sessionId, "pending");
    const files = res.files || [];
    const busy = files.some(
      (f) =>
        f.kind !== "out" &&
        f.extract_status !== "ready" &&
        f.extract_status !== "failed" &&
        f.extract_status !== "skipped"
    );
    if (!busy) return true;
    await new Promise((r) => setTimeout(r, intervalMs));
  }
  return false;
}

export const uploadWorkspaceFiles = (sessionId: string, files: File[]) => {
  const fd = new FormData();
  files.forEach((f) => fd.append("files", f));
  return request.post<any, { session_id: string; items: WorkspaceUploadItem[] }>(
    `/api/workspace/sessions/${sessionId}/upload`,
    fd,
    {
      headers: { "Content-Type": "multipart/form-data" },
      // 与知识库上传对齐；默认 30s 大文件经隧道易超时，前端会误报「检查后端是否启动」
      timeout: 120000,
    }
  );
};

export const deleteWorkspaceFile = (sessionId: string, fileId: number) =>
  request.delete(`/api/workspace/sessions/${sessionId}/files/${fileId}`);

/** 相对路径（Markdown / 工具返回）；浏览器直接打开不会带 Bearer，需走 downloadWorkspaceFile */
export function workspaceDownloadUrl(sessionId: string, fileId: number): string {
  return `/api/workspace/sessions/${sessionId}/files/${fileId}/download`;
}

const WS_DOWNLOAD_RE =
  /\/api\/workspace\/sessions\/([^/]+)\/files\/(\d+)\/download\/?(?:[?#].*)?$/i;

/** 从工具返回的 download_path 解析 session + file_id */
export function parseWorkspaceDownloadPath(
  href: string
): { sessionId: string; fileId: number } | null {
  try {
    const path = href.startsWith("http")
      ? new URL(href).pathname
      : href.split("?")[0];
    const m = path.match(WS_DOWNLOAD_RE);
    if (!m) return null;
    return { sessionId: m[1], fileId: Number(m[2]) };
  } catch {
    return null;
  }
}

function filenameFromContentDisposition(header: string | null): string | null {
  if (!header) return null;
  const utf = /filename\*=UTF-8''([^;]+)/i.exec(header);
  if (utf?.[1]) {
    try {
      return decodeURIComponent(utf[1].trim());
    } catch {
      return utf[1].trim();
    }
  }
  const plain = /filename="?([^";]+)"?/i.exec(header);
  return plain?.[1]?.trim() || null;
}

/**
 * 带 Authorization 拉取并触发浏览器下载。
 * 不能依赖 a 标签直链：下载接口要 Bearer，SPA 地址栏出现 :5173/api/... 时往往是 401。
 */
export async function downloadWorkspaceFile(
  sessionId: string,
  fileId: number,
  fallbackName?: string
): Promise<void> {
  const token = localStorage.getItem("access_token") || "";
  const url = workspaceDownloadUrl(sessionId, fileId);
  const res = await fetch(url, {
    headers: token ? { Authorization: `Bearer ${token}` } : {},
  });
  if (!res.ok) {
    const detail = await res.text().catch(() => "");
    // eslint-disable-next-line no-console
    console.error("workspace download failed", res.status, detail);
    message.error(
      res.status === 401 ? "登录已失效，请重新登录后再下载" : "下载失败"
    );
    if (res.status === 401) {
      localStorage.removeItem("access_token");
      localStorage.removeItem("user_info");
      if (!window.location.pathname.includes("/login")) {
        window.location.href = "/login";
      }
    }
    return;
  }
  const blob = await res.blob();
  const name =
    filenameFromContentDisposition(res.headers.get("Content-Disposition")) ||
    fallbackName ||
    `workspace-${fileId}`;
  const objectUrl = URL.createObjectURL(blob);
  const a = document.createElement("a");
  a.href = objectUrl;
  a.download = name;
  document.body.appendChild(a);
  a.click();
  a.remove();
  URL.revokeObjectURL(objectUrl);
}

export async function downloadWorkspaceFileFromHref(
  href: string,
  fallbackName?: string
): Promise<boolean> {
  const parsed = parseWorkspaceDownloadPath(href);
  if (!parsed) return false;
  await downloadWorkspaceFile(parsed.sessionId, parsed.fileId, fallbackName);
  return true;
}

/** 手动触发会话工作区 GC（仅 admin；清过期附件 + .tmp 孤儿） */
export type WorkspaceGcResult = {
  expired_deleted?: number;
  tmp_orphans_deleted?: number;
};

export const runWorkspaceGc = () =>
  request.post<
    any,
    { success?: boolean; message?: string; data?: WorkspaceGcResult }
  >("/api/workspace/gc");
