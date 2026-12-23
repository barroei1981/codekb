import { useQuery, useQueryClient } from "@tanstack/react-query";
import { api, ApiError } from "../../api/client";

export const CHAT_LIST_KEY = ["chats"];

export function useChatHistory() {
  const queryClient = useQueryClient();
  const { data: chats, error } = useQuery({ queryKey: CHAT_LIST_KEY, queryFn: () => api.listChats() });
  const refresh = () => queryClient.invalidateQueries({ queryKey: CHAT_LIST_KEY });

  const remove = async (chatId: string) => {
    try {
      await api.deleteChat(chatId);
    } catch (e) {
      // Already gone is what the user asked for.
      if (!(e instanceof ApiError && e.status === 404)) throw e;
    }
    await refresh();
  };

  return { chats, error, remove };
}
