import { useState } from "react";
import { useTranslation } from "react-i18next";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import FormField from "@cloudscape-design/components/form-field";
import Header from "@cloudscape-design/components/header";
import Input from "@cloudscape-design/components/input";
import Select from "@cloudscape-design/components/select";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Spinner from "@cloudscape-design/components/spinner";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { api, ApiError } from "../../../api/client";
import type { InvalidEntry } from "../../../api/http";
import type { LanguagePattern } from "../../../api/spaceSettings";
import { busyMessage } from "../SpaceRunActions";
import { useLanguagePatterns } from "./useLanguagePatterns";

// The server's limit on the number of entries.
const MAX_PATTERNS = 200;

// A locale key ending in "_many" reads as a plural form, so that reason has another key.
const invalidMessageKey = (reason: string) =>
  `spaceSettings.languagePatterns.invalid.${reason === "too_many" ? "limit" : reason}`;

function PatternList({ label, patterns }: { label: string; patterns: LanguagePattern[] }) {
  const { t } = useTranslation();
  return (
    <div>
      <Box variant="awsui-key-label">{label}</Box>
      {patterns.length === 0 ? (
        <Box color="text-body-secondary">{t("spaceSettings.languagePatterns.none")}</Box>
      ) : (
        patterns.map(({ pattern, language }, index) => (
          <div key={index}>
            <Box variant="code">{pattern}</Box> {language}
          </div>
        ))
      )}
    </div>
  );
}

export default function LanguagePatternsSection({ spaceId, lockedReason }: { spaceId: string; lockedReason?: string }) {
  const { t } = useTranslation();
  const { patterns, loadError, setSpacePatterns } = useLanguagePatterns(spaceId);
  // Null until the user edits, so a reload of the saved list is shown as it arrives.
  const [draft, setDraft] = useState<LanguagePattern[] | null>(null);
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);
  const [invalidEntries, setInvalidEntries] = useState<InvalidEntry[]>([]);

  if (!patterns) {
    return loadError ? (
      <Alert type="error">{t("spaceSettings.languagePatterns.loadFailed")}</Alert>
    ) : (
      <Spinner />
    );
  }

  const rows = draft ?? patterns.space;

  const edit = (next: LanguagePattern[]) => {
    setDraft(next);
    setSaved(false);
  };
  const change = (index: number, field: Partial<LanguagePattern>) =>
    edit(rows.map((row, position) => (position === index ? { ...row, ...field } : row)));

  const save = async () => {
    setSaved(false);
    setInvalidEntries([]);
    setErrorText(null);
    setSaving(true);
    try {
      setSpacePatterns((await api.putLanguagePatterns(spaceId, rows)).space);
      setDraft(null);
      setSaved(true);
    } catch (e: any) {
      if (e instanceof ApiError && e.invalidEntries) setInvalidEntries(e.invalidEntries);
      else {
        setErrorText(
          e instanceof ApiError && e.isAuthz
            ? e.displayMessage
            : busyMessage(t, e) ?? t("spaceSettings.languagePatterns.saveFailed", { message: e.message }),
        );
      }
    } finally {
      setSaving(false);
    }
  };

  return (
    <SpaceBetween size="m">
      <Header variant="h3" description={t("spaceSettings.languagePatterns.help")}>
        {t("spaceSettings.languagePatterns.title")}
      </Header>
      <PatternList label={t("spaceSettings.languagePatterns.deploymentHeading")} patterns={patterns.deployment} />
      {patterns.editable ? (
        <SpaceBetween size="s">
          {rows.map((row, index) => (
            <SpaceBetween key={index} direction="horizontal" size="s">
              <FormField label={t("spaceSettings.languagePatterns.pattern")}>
                <Input value={row.pattern} spellcheck={false} onChange={({ detail }) => change(index, { pattern: detail.value })} />
              </FormField>
              <FormField label={t("spaceSettings.languagePatterns.language")}>
                <Select
                  selectedOption={{ value: row.language }}
                  options={patterns.languages.map((language) => ({ value: language }))}
                  onChange={({ detail }) => change(index, { language: detail.selectedOption.value! })}
                />
              </FormField>
              <FormField label={" "}>
                <Button onClick={() => edit(rows.filter((_row, position) => position !== index))}>
                  {t("spaceSettings.languagePatterns.remove")}
                </Button>
              </FormField>
            </SpaceBetween>
          ))}
          <Button
            onClick={() => edit([...rows, { pattern: "", language: patterns.languages[0] }])}
            disabled={rows.length >= MAX_PATTERNS}
          >
            {t("spaceSettings.languagePatterns.add")}
          </Button>
          {invalidEntries.length > 0 && (
            <Alert type="error">
              {invalidEntries.map((invalid) => (
                <div key={invalid.index}>
                  {t(invalidMessageKey(invalid.reason), { index: invalid.index + 1 })}
                </div>
              ))}
            </Alert>
          )}
          {errorText && <Alert type="error">{errorText}</Alert>}
          <Button onClick={save} loading={saving} disabled={!!lockedReason} disabledReason={lockedReason}>
            {t("spaceSettings.languagePatterns.save")}
          </Button>
          {saved && <StatusIndicator type="success">{t("spaceSettings.languagePatterns.saved")}</StatusIndicator>}
        </SpaceBetween>
      ) : (
        <SpaceBetween size="s">
          <PatternList label={t("spaceSettings.languagePatterns.spaceHeading")} patterns={patterns.space} />
          <Box color="text-body-secondary">{t("spaceSettings.languagePatterns.readOnly")}</Box>
        </SpaceBetween>
      )}
    </SpaceBetween>
  );
}
