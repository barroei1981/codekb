import { useTranslation } from "react-i18next";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { SpaceStatusIndicator } from "../../components/SpaceStatusIndicator";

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
  return (
    <SpaceStatusIndicator
      status={status}
      labelKeys={{ REFRESH_FAILED: "createSpace.statusRefreshFailed" }}
      fallback={<StatusIndicator type="loading">{status ?? t("createSpace.statusUnknown")}</StatusIndicator>}
    />
  );
}
