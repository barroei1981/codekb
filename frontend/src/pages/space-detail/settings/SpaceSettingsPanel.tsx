import { useState } from "react";
import { useTranslation } from "react-i18next";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import IgnorePatternsSection from "./IgnorePatternsSection";

/** The settings of one space. Its sections load only once it has been opened. */
export default function SpaceSettingsPanel({ spaceId, lockedReason }: { spaceId: string; lockedReason?: string }) {
  const { t } = useTranslation();
  const [opened, setOpened] = useState(false);
  return (
    <ExpandableSection
      variant="container"
      headerText={t("spaceSettings.title")}
      onChange={({ detail }) => detail.expanded && setOpened(true)}
    >
      {opened && <IgnorePatternsSection key={spaceId} spaceId={spaceId} lockedReason={lockedReason} />}
    </ExpandableSection>
  );
}
