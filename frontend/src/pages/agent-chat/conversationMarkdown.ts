import type { TFunction } from "i18next";

/**
 * Assemble the whole conversation into a single Markdown document: a title,
 * then each turn under its own heading. Mirrors the "Copy as Markdown" export
 * on the Space Overview and Hyperspace Overview pages.
 */
export function conversationToMarkdown(
  messages: { role: "user" | "assistant"; content: string }[],
  scopeLabel: string,
  agentMode: "chat" | "impact_analysis",
  t: TFunction,
): string {
  const title =
    `# ${t("agentChat.mdTitle")}${agentMode === "impact_analysis" ? ` — ${t("agentChat.modeImpactAnalysis")}` : ""}` +
    (scopeLabel ? ` — ${scopeLabel}` : "");
  return [
    title,
    "",
    ...messages.flatMap((m) => [
      `## ${m.role === "user" ? t("agentChat.you") : "Agent Hopper"}`,
      "",
      m.content.trim(),
      "",
    ]),
  ].join("\n");
}
