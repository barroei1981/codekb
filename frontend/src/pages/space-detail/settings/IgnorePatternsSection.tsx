import { useState } from "react";
import { useTranslation } from "react-i18next";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import FormField from "@cloudscape-design/components/form-field";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Spinner from "@cloudscape-design/components/spinner";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Textarea from "@cloudscape-design/components/textarea";
import { api, ApiError, type InvalidLine } from "../../../api/client";
import { busyMessage } from "../SpaceRunActions";
import { useIgnorePatterns } from "./useIgnorePatterns";

// The server's limits; past them it answers with a validation error that names no line.
const MAX_PATTERNS = 200;
const MAX_PATTERN_LENGTH = 512;

function PatternList({ label, patterns }: { label: string; patterns: string[] }) {
  const { t } = useTranslation();
  return (
    <div>
      <Box variant="awsui-key-label">{label}</Box>
      {patterns.length === 0 ? (
        <Box color="text-body-secondary">{t("spaceSettings.ignore.none")}</Box>
      ) : (
        patterns.map((pattern, index) => (
          <div key={index}>
            <Box variant="code">{pattern}</Box>
          </div>
        ))
      )}
    </div>
  );
}

export default function IgnorePatternsSection({ spaceId, lockedReason }: { spaceId: string; lockedReason?: string }) {
  const { t } = useTranslation();
  const { patterns, loadError, setPatterns } = useIgnorePatterns(spaceId);
  // Null until the user types, so a reload of the saved list is shown as it arrives.
  const [draft, setDraft] = useState<string | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [invalidLines, setInvalidLines] = useState<InvalidLine[]>([]);

  if (!patterns) {
    return loadError ? (
      <Alert type="error">{t("spaceSettings.ignore.loadFailed")}</Alert>
    ) : (
      <Spinner />
    );
  }

  const text = draft ?? patterns.space.join("\n");

  const save = async () => {
    setSaved(false);
    setInvalidLines([]);
    setErrorText(null);
    const lines = text.trimEnd() ? text.trimEnd().split("\n") : [];
    if (lines.length > MAX_PATTERNS || lines.some((line) => line.length > MAX_PATTERN_LENGTH)) {
      setErrorText(t("spaceSettings.ignore.tooLong", { patterns: MAX_PATTERNS, characters: MAX_PATTERN_LENGTH }));
      return;
    }
    setSaving(true);
    try {
      setPatterns(await api.putIgnorePatterns(spaceId, lines));
      setDraft(null);
      setSaved(true);
    } catch (e: any) {
      if (e instanceof ApiError && e.invalidLines) setInvalidLines(e.invalidLines);
      else {
        setErrorText(
          e instanceof ApiError && e.isAuthz
            ? e.displayMessage
            : busyMessage(t, e) ?? t("spaceSettings.ignore.saveFailed", { message: e.message }),
        );
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <SpaceBetween size="m">
      <Header variant="h3">{t("spaceSettings.ignore.title")}</Header>
      <PatternList label={t("spaceSettings.ignore.deployment")} patterns={patterns.deployment} />
      <PatternList label={t("spaceSettings.ignore.repository")} patterns={patterns.repository} />
      {patterns.editable ? (
        <SpaceBetween size="s">
          <FormField label={t("spaceSettings.ignore.space")} description={t("spaceSettings.ignore.help")} stretch>
            <Textarea
              value={text}
              rows={6}
              spellcheck={false}
              onChange={({ detail }) => {
                setDraft(detail.value);
                setSaved(false);
              }}
            />
          </FormField>
          {invalidLines.length > 0 && (
            <Alert type="error" header={t("spaceSettings.ignore.invalidSummary")}>
              {invalidLines.map((invalid) => (
                <div key={invalid.line}>
                  {t("spaceSettings.ignore.invalidLine", { line: invalid.line, reason: invalid.reason })}
                </div>
              ))}
            </Alert>
          )}
          {errorText && <Alert type="error">{errorText}</Alert>}
          <Button onClick={save} loading={saving} disabled={!!lockedReason} disabledReason={lockedReason}>
            {t("spaceSettings.ignore.save")}
          </Button>
          {saved && <StatusIndicator type="success">{t("spaceSettings.ignore.saved")}</StatusIndicator>}
        </SpaceBetween>
      ) : (
        <SpaceBetween size="s">
          <PatternList label={t("spaceSettings.ignore.space")} patterns={patterns.space} />
          <Box color="text-body-secondary">{t("spaceSettings.ignore.readOnly")}</Box>
        </SpaceBetween>
      )}
    </SpaceBetween>
  );
}
