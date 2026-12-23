import { useState } from "react";
import { useTranslation } from "react-i18next";
import Alert from "@cloudscape-design/components/alert";
import Badge from "@cloudscape-design/components/badge";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import Modal from "@cloudscape-design/components/modal";
import SpaceBetween from "@cloudscape-design/components/space-between";
import { api } from "../../api/client";
import type { ChatSummary, SavedChat } from "../../api/chats";
import { useChatHistory } from "./useChatHistory";

/** The user's saved chats, newest first, to reopen or delete. */
export default function ChatHistoryPanel({
  activeChatId,
  onOpen,
  onDeleted,
  disabled,
}: {
  activeChatId: string | null;
  onOpen: (chat: SavedChat) => void;
  /** Called when the chat on screen was deleted. */
  onDeleted: () => void;
  disabled: boolean;
}) {
  const { t, i18n } = useTranslation();
  const { chats, error, remove } = useChatHistory();
  const [pendingDelete, setPendingDelete] = useState<ChatSummary | null>(null);
  const [failure, setFailure] = useState<string | null>(null);

  const open = async (chatId: string) => {
    setFailure(null);
    try {
      onOpen(await api.getChat(chatId));
    } catch {
      setFailure(t("chatHistory.loadError"));
    }
  };

  const confirmDelete = async () => {
    const chatId = pendingDelete!.chat_id;
    setPendingDelete(null);
    setFailure(null);
    try {
      await remove(chatId);
      if (chatId === activeChatId) onDeleted();
    } catch {
      setFailure(t("chatHistory.deleteError"));
    }
  };

  return (
    <ExpandableSection variant="container" headerText={t("chatHistory.title")}>
      <SpaceBetween size="s">
        {error && <Alert type="error">{t("chatHistory.loadError")}</Alert>}
        {failure && <Alert type="error">{failure}</Alert>}
        {chats?.length === 0 && <Box color="text-body-secondary">{t("chatHistory.empty")}</Box>}
        {chats?.map((chat) => (
          <SpaceBetween key={chat.chat_id} direction="horizontal" size="s" alignItems="center">
            <Button variant="inline-link" disabled={disabled} onClick={() => void open(chat.chat_id)}>
              {chat.title}
            </Button>
            {chat.stopped && <Badge color="grey">{t("chatHistory.stoppedBadge")}</Badge>}
            <Box variant="small" color="text-body-secondary">
              {t("chatHistory.updated", { when: new Date(chat.updated_at).toLocaleString(i18n.language) })}
            </Box>
            <Button
              variant="inline-icon"
              iconName="remove"
              disabled={disabled}
              ariaLabel={t("chatHistory.deleteLabel", { title: chat.title })}
              onClick={() => setPendingDelete(chat)}
            />
          </SpaceBetween>
        ))}
      </SpaceBetween>
      <Modal
        visible={pendingDelete !== null}
        onDismiss={() => setPendingDelete(null)}
        header={t("chatHistory.deleteTitle")}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              <Button onClick={() => setPendingDelete(null)}>{t("common.cancel")}</Button>
              <Button variant="primary" onClick={() => void confirmDelete()}>{t("chatHistory.delete")}</Button>
            </SpaceBetween>
          </Box>
        }
      >
        {t("chatHistory.deleteBody", { title: pendingDelete?.title ?? "" })}
      </Modal>
    </ExpandableSection>
  );
}
