import { useTranslation } from "react-i18next";
import Popover from "@cloudscape-design/components/popover";
import Icon from "@cloudscape-design/components/icon";
import LanguagePills, { SUPPORTED_LANGUAGES } from "../../components/LanguagePills";

// Languages CodeKB can currently analyze are shown as colored pills so the
// names stand out, helping users avoid pointing CodeKB at an unsupported
// codebase. The list itself lives in LanguagePills alongside the colors.

// Renders the supported languages as colored pills, consistent with the
// Overview screen.
export function SupportedLanguageBadges() {
  return <LanguagePills languages={SUPPORTED_LANGUAGES} />;
}

// Small info icon that reveals help text on hover/click. Use next to a field
// label to give guidance without cluttering the form.
function InfoTooltip({ content }: { content: React.ReactNode }) {
  const { t } = useTranslation();
  return (
    <Popover
      dismissButton={false}
      position="top"
      size="medium"
      triggerType="custom"
      content={content}
    >
      <span style={{ cursor: "help", color: "#5f6b7a" }} aria-label={t("common.moreInformation")}>
        <Icon name="status-info" size="small" />
      </span>
    </Popover>
  );
}

// Render a field label with an inline info tooltip.
export function LabelWithInfo({
  label,
  optional,
  info,
}: {
  label: string;
  optional?: boolean;
  info: React.ReactNode;
}) {
  const { t } = useTranslation();
  return (
    <span>
      {label} {optional && <i>{t("common.optional")}</i>} <InfoTooltip content={info} />
    </span>
  );
}
