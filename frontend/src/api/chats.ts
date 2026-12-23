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
}

export const chatsApi = {
  listChats: () => request<ChatSummary[]>("/agent/chats"),

  getChat: (id: string) => request<SavedChat>(`/agent/chats/${id}`),

  deleteChat: (id: string) => request<void>(`/agent/chats/${id}`, { method: "DELETE" }),
};
