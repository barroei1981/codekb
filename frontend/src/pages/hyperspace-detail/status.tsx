import type { TFunction } from "i18next";
import StatusIndicator, { StatusIndicatorProps } from "@cloudscape-design/components/status-indicator";

export function staleReasonText(
  r: {
    reason: string;
    from_commit?: string;
    to_commit?: string;
  },
  t: TFunction,
): string {
  const short = (c?: string) => (c ? c.slice(0, 8) : t("hyperspaceDetail.staleUnknownCommit"));
  switch (r.reason) {
    case "code_changed":
      return t("hyperspaceDetail.staleCodeChanged", { from: short(r.from_commit), to: short(r.to_commit) });
    case "member_added":
      return t("hyperspaceDetail.staleMemberAdded");
    case "member_removed":
      return t("hyperspaceDetail.staleMemberRemoved");
    case "space_missing":
      return t("hyperspaceDetail.staleSpaceMissing");
    case "not_ready":
      return t("hyperspaceDetail.staleNotReady");
    default:
      return r.reason;
  }
}

export function statusIndicator(status: string, t: TFunction): JSX.Element {
  const map: Record<string, StatusIndicatorProps.Type> = {
    READY: "success",
    FAILED: "error",
    REFRESH_FAILED: "error",
    MISSING: "error",
    ANALYZING: "in-progress",
    SUBMITTED: "in-progress",
    SUMMARIZING: "in-progress",
    REFRESHING: "in-progress",
  };
  const type = map[status] ?? "pending";
  const labelKeys: Record<string, string> = {
    MISSING: "common.statusDeleted",
    READY: "common.statusReady",
    FAILED: "common.statusFailed",
    REFRESH_FAILED: "hyperspaceDetail.statusRefreshFailed",
    ANALYZING: "common.statusAnalyzing",
    SUBMITTED: "hyperspaceDetail.statusSubmitted",
    SUMMARIZING: "common.statusSummarizing",
    REFRESHING: "common.statusRefreshing",
  };
  const label = labelKeys[status]
    ? t(labelKeys[status])
    : status.charAt(0) + status.slice(1).toLowerCase();
  return <StatusIndicator type={type}>{label}</StatusIndicator>;
}
