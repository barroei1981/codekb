import type { StatusIndicatorProps } from "@cloudscape-design/components/status-indicator";

/** Chat, search and hyperspaces use these; a failed or stopped refresh keeps the last indexed snapshot. */
export const isQueryable = (status?: string) =>
  status === "READY" || status === "REFRESH_FAILED" || status === "STOPPED";

export const hasReadableSnapshot = (status?: string) => isQueryable(status) || status === "REFRESHING";

/** No run will change these, so a space page stops polling. */
export const isSettled = (status?: string) => isQueryable(status) || status === "FAILED" || status === "NOT_FOUND";

export const isRunning = (status?: string) =>
  status === "SUBMITTED" || status === "ANALYZING" || status === "SUMMARIZING" || status === "REFRESHING";

/** Every status the backend writes for a space, and MISSING for a deleted hyperspace member. */
export const SPACE_STATUS_VIEWS: Record<string, { type: StatusIndicatorProps.Type; labelKey: string }> = {
  PENDING_UPLOAD: { type: "pending", labelKey: "common.statusPendingUpload" },
  SUBMITTED: { type: "in-progress", labelKey: "common.statusAnalyzing" },
  ANALYZING: { type: "in-progress", labelKey: "common.statusAnalyzing" },
  SUMMARIZING: { type: "in-progress", labelKey: "common.statusSummarizing" },
  REFRESHING: { type: "in-progress", labelKey: "common.statusRefreshing" },
  READY: { type: "success", labelKey: "common.statusReady" },
  FAILED: { type: "error", labelKey: "common.statusFailed" },
  REFRESH_FAILED: { type: "error", labelKey: "common.statusRefreshFailed" },
  STOPPED: { type: "stopped", labelKey: "common.statusStopped" },
  DELETING: { type: "in-progress", labelKey: "common.statusDeleting" },
  NOT_FOUND: { type: "pending", labelKey: "common.statusNotFound" },
  MISSING: { type: "error", labelKey: "common.statusDeleted" },
  ERROR: { type: "warning", labelKey: "common.statusUnavailable" },
  UNKNOWN: { type: "warning", labelKey: "common.statusUnavailable" },
};
