import { useState } from "react";
import { useTranslation } from "react-i18next";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import IgnorePatternsSection from "./IgnorePatternsSection";
import LanguagePatternsSection from "./LanguagePatternsSection";
import ModelSection from "./ModelSection";
import SpaceBetween from "@cloudscape-design/components/space-between";

/** The settings of one space. Its sections load only once it has been opened. */
export default function SpaceSettingsPanel({
  spaceId,
  modelId,
  loadStatus,
  lockedReason,
}: {
  spaceId: string;
  modelId: string | null;
  loadStatus: () => Promise<unknown>;
  lockedReason?: string;
}) {
  const { t } = useTranslation();
  const [opened, setOpened] = useState(false);
  return (
    <ExpandableSection
      variant="container"
      headerText={t("spaceSettings.title")}
      onChange={({ detail }) => detail.expanded && setOpened(true)}
    >
      {opened && (
        <SpaceBetween key={spaceId} size="l">
          <IgnorePatternsSection spaceId={spaceId} lockedReason={lockedReason} />
          <LanguagePatternsSection spaceId={spaceId} lockedReason={lockedReason} />
          <ModelSection spaceId={spaceId} modelId={modelId} loadStatus={loadStatus} lockedReason={lockedReason} />
        </SpaceBetween>
      )}
    </ExpandableSection>
  );
}
