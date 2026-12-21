import { useTranslation } from "react-i18next";
import StatusIndicator from "@cloudscape-design/components/status-indicator";

// Short date for the duplicate list (mirrors SpaceList's formatter).
export function formatSpaceDate(iso?: string): string {
  if (!iso) return "";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return iso;
  return d.toLocaleString(undefined, { year: "numeric", month: "short", day: "numeric" });
}

// Status as a Cloudscape StatusIndicator, consistent with the Spaces list.
export function DuplicateStatus({ status }: { status?: string }) {
  const { t } = useTranslation();
  if (status === "READY") return <StatusIndicator type="success">{t("common.statusReady")}</StatusIndicator>;
  if (status === "FAILED") return <StatusIndicator type="error">{t("common.statusFailed")}</StatusIndicator>;
  if (status === "REFRESH_FAILED") return <StatusIndicator type="error">{t("createSpace.statusRefreshFailed")}</StatusIndicator>;
  if (["ANALYZING", "SUBMITTED", "SUMMARIZING", "REFRESHING"].includes(status ?? "")) {
    const label =
      status === "SUMMARIZING"
        ? t("common.statusSummarizing")
        : status === "REFRESHING"
          ? t("common.statusRefreshing")
          : t("common.statusAnalyzing");
    return <StatusIndicator type="in-progress">{label}</StatusIndicator>;
  }
  return <StatusIndicator type="loading">{status ?? t("createSpace.statusUnknown")}</StatusIndicator>;
}
