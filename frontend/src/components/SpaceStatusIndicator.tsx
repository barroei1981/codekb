import type { ReactNode } from "react";
import { useTranslation } from "react-i18next";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { SPACE_STATUS_VIEWS } from "../spaceStatus";

export function SpaceStatusIndicator({
  status,
  labelKeys = {},
  fallback,
}: {
  status: string | undefined;
  /** Page-specific wording for some statuses. */
  labelKeys?: Record<string, string>;
  fallback: ReactNode;
}) {
  const { t } = useTranslation();
  const view = SPACE_STATUS_VIEWS[status ?? ""];
  if (!view) return <>{fallback}</>;
  return <StatusIndicator type={view.type}>{t(labelKeys[status!] ?? view.labelKey)}</StatusIndicator>;
}
