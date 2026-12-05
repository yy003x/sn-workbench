import {
ChevronRight,
FileText,
Sparkles
} from "lucide-react";
import { Markdown } from "../components/Markdown";
import type {
ChatMessage
} from "../types";
import { formatTime } from "../workbenchState";
export function MessageBubble({ message, progressActivity, onPreview }: {
  message: ChatMessage;
  progressActivity?: string;
  onPreview: (path: string) => Promise<void>;
}) {
  const user = message.role === "user";
  const content = !user && message.pending && progressActivity ? progressActivity : message.content;
  return (
    <article className={`chat-message ${user ? "from-user" : "from-agent"} ${message.pending ? "pending" : ""}`}>
      {!user && <div className="message-avatar"><Sparkles size={15} /></div>}
      <div className="message-content">
        <div className="message-label">
          <strong>{user ? "你" : "Workbench"}</strong>
          {message.profile_id && <code>{message.profile_id}</code>}
          <span>{message.pending ? "发送中…" : formatTime(message.ts)}</span>
        </div>
        <div className="message-surface">
          {user ? <p>{content}</p> : <Markdown content={content || ""} />}
          {(message.artifacts ?? []).length > 0 && (
            <div className="message-files">
              {(message.artifacts ?? []).map((file, index) => (
                <button key={`${message.id}-${file.path || index}`} onClick={() => file.path && void onPreview(file.path)}>
                  <FileText size={16} /><span>{file.label || file.name || "任务产物"}</span><ChevronRight size={14} />
                </button>
              ))}
            </div>
          )}
        </div>
      </div>
    </article>
  );
}
