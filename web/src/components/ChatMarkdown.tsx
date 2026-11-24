import type { Components } from "react-markdown";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import {
  downloadWorkspaceFileFromHref,
  parseWorkspaceDownloadPath,
} from "@/api/workspace";

type Props = {
  content: string;
  /** 用户气泡用反色，避免链接/代码块难辨认 */
  tone?: "assistant" | "user";
};

/**
 * 对话气泡 Markdown 渲染。
 * - 默认不启用 raw HTML（无 rehype-raw），避免模型输出注入
 * - GFM：表格 / 删除线 / 任务列表等
 * - 工作区 download 链接走带 Bearer 的 blob 下载（勿整页跳到 :5173/api/...）
 */
export default function ChatMarkdown({ content, tone = "assistant" }: Props) {
  const text = (content || "").trim();
  if (!text) return null;

  const components: Components = {
    a: ({ href, children, ...rest }) => {
      const raw = href || "";
      const isWs = Boolean(parseWorkspaceDownloadPath(raw));
      if (isWs) {
        return (
          <a
            {...rest}
            href={raw}
            onClick={(e) => {
              e.preventDefault();
              void downloadWorkspaceFileFromHref(
                raw,
                typeof children === "string" ? children : undefined
              );
            }}
          >
            {children}
          </a>
        );
      }
      return (
        <a {...rest} href={href} target="_blank" rel="noreferrer">
          {children}
        </a>
      );
    },
  };

  return (
    <div className={`chat-md chat-md--${tone}`}>
      <ReactMarkdown remarkPlugins={[remarkGfm]} components={components}>
        {text}
      </ReactMarkdown>
    </div>
  );
}
