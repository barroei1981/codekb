import { useTranslation } from "react-i18next";
import Box from "@cloudscape-design/components/box";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import type { MemberReference } from "../../api/memberReferences";

const STATUS_TYPES = { resolved: "success", unresolved: "error", ambiguous: "warning" } as const;

/** The source's own words kept with a reference; the reason has its own translation. */
function detailText(detail: MemberReference["detail"]): string {
  return Object.entries(detail ?? {})
    .filter(([key, value]) => key !== "unresolved_reason" && value)
    .map(([key, value]) => `${key}: ${value}`)
    .join(", ");
}

export default function MemberReferencesPanel({
  references,
  displayNames,
}: {
  references: MemberReference[];
  /** Labels for component ids; an id without one is shown as it is. */
  displayNames: Record<string, string>;
}) {
  const { t } = useTranslation();
  const label = (id: string) => displayNames[id] ?? id;
  return (
    <SpaceBetween size="xs">
      <Box variant="awsui-key-label">{t("memberRefs.title")}</Box>
      {references.map((reference, index) => (
        <div key={index}>
          <SpaceBetween direction="horizontal" size="xs">
            <StatusIndicator type={STATUS_TYPES[reference.status]}>
              {t(`memberRefs.status.${reference.status}`)}
            </StatusIndicator>
            <span>{t(`memberRefs.kind.${reference.kind}`)}</span>
            {reference.target_name && <Box variant="code">{reference.target_name}</Box>}
            <Box color="text-body-secondary">{t("memberRefs.line", { line: reference.line })}</Box>
            {reference.reason && <span>{t(`memberRefs.reason.${reference.reason}`)}</span>}
            {reference.status === "ambiguous" && (
              <span>
                {t("memberRefs.candidates")}: {reference.target_ids.map(label).join(", ")}
              </span>
            )}
            <Box color="text-body-secondary">{detailText(reference.detail)}</Box>
          </SpaceBetween>
        </div>
      ))}
    </SpaceBetween>
  );
}
