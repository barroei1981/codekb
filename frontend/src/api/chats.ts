import { request } from "./http";

export interface ChatSummary {
  chat_id: string;
  title: string;
  model_id: string | null;
  updated_at: string;
  stopped: boolean;
}

export interface SavedChat extends ChatSummary {
  created_at: string;
  history: { role: "user" | "assistant"; content: string }[];
  mode: "chat" | "impact_analysis";
  /** Null when the chat searched every space. */
  space_ids: string[] | null;
  /** Usage of the last answer; `estimated` names what the provider did not report. */
  token_usage?: {
    by_model?: Record<string, { input: number; output: number }>;
    totals?: { input: number; output: number; total: number };
    estimated?: { input: number; output: number };
  } | null;
  /** True while an answer is still being written, or was never ended. */
  pending?: boolean;
  /** True when the last answer failed. */
  failed?: boolean;
  /** Usage of every answer of the chat, per model. */
  usage_total?: SavedChat["token_usage"];
  pricing_url?: string;
}

export const chatsApi = {
  listChats: () => request<ChatSummary[]>("/agent/chats"),

  getChat: (id: string) => request<SavedChat>(`/agent/chats/${id}`),

  deleteChat: (id: string) => request<void>(`/agent/chats/${id}`, { method: "DELETE" }),
};
