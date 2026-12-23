import type { TFunction } from "i18next";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { SpaceStatusIndicator } from "../../components/SpaceStatusIndicator";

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

export function statusIndicator(status: string): JSX.Element {
  return (
    <SpaceStatusIndicator
      status={status}
      labelKeys={{ REFRESH_FAILED: "hyperspaceDetail.statusRefreshFailed", SUBMITTED: "hyperspaceDetail.statusSubmitted" }}
      fallback={<StatusIndicator type="pending">{status.charAt(0) + status.slice(1).toLowerCase()}</StatusIndicator>}
    />
  );
}
