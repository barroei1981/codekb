import { useEffect, useRef, type Dispatch, type SetStateAction } from "react";
import { useQueryClient } from "@tanstack/react-query";
import { api } from "../../api/client";
import type { SavedChat } from "../../api/chats";
import { CHAT_LIST_KEY } from "./useChatHistory";

// The server saves a stopped answer after the connection has closed, so it may not be there yet.
const RETRY_DELAYS_MS = [200, 500, 1000, 2000, 4000];

/** The usage saved for a chat's last answer, as the fields a message shows it from. */
const savedUsage = (chat: SavedChat) => ({
  tokenUsage: chat.token_usage ?? undefined,
  pricingUrl: chat.pricing_url,
});

/** The message of an answer that failed: what had arrived, and what it used. */
export const failedAnswer = <Step>(
  content: string,
  steps: Step[],
  failure: { token_usage?: NonNullable<SavedChat["token_usage"]>; pricing_url?: string },
) => ({
  content,
  steps: steps.length > 0 ? [...steps] : undefined,
  tokenUsage: failure.token_usage,
  pricingUrl: failure.pricing_url,
  failed: true,
});

/** A saved chat as the page's messages; its usage is that of the last answer. */
export const savedMessages = (chat: SavedChat) =>
  chat.history.map((turn, index) => ({
    ...turn,
    ...(index === chat.history.length - 1 && { ...savedUsage(chat), failed: chat.failed }),
    timestamp: new Date(chat.updated_at),
  }));

/** The saved chat once it holds the stopped answer to `question`, or undefined if it never does. */
async function savedStoppedAnswer(
  chatId: string,
  turns: number,
  question: string,
  wanted: () => boolean,
): Promise<SavedChat | undefined> {
  for (const delay of RETRY_DELAYS_MS) {
    await new Promise((resolve) => setTimeout(resolve, delay));
    if (!wanted()) return undefined;
    const chat = await api.getChat(chatId).catch(() => undefined);
    if (chat?.stopped && !chat.pending && chat.history.length === turns && chat.history[turns - 2].content === question) return chat;
  }
  return undefined;
}

/** A stopped stream never delivers its usage, so it is added to the answer from the saved chat. */
export function useStoppedUsage<Message extends object>(setMessages: Dispatch<SetStateAction<Message[]>>) {
  const queryClient = useQueryClient();
  const onPage = useRef(true);
  useEffect(() => {
    onPage.current = true;
    return () => {
      onPage.current = false;
    };
  }, []);

  return async (chatId: string, turns: number, question: string, answer: Message) => {
    const saved = await savedStoppedAnswer(chatId, turns, question, () => onPage.current);
    if (!saved) return;
    setMessages((prev) => prev.map((message) => (message === answer ? { ...message, ...savedUsage(saved) } : message)));
    void queryClient.invalidateQueries({ queryKey: CHAT_LIST_KEY });
  };
}
