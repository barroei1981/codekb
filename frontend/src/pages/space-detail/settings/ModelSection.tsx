import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery } from "@tanstack/react-query";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import ModelSelect from "../../../components/ModelSelect";
import { api, ApiError } from "../../../api/client";
import { busyMessage } from "../SpaceRunActions";
import { useIgnorePatterns } from "./useIgnorePatterns";

export default function ModelSection({
  spaceId,
  modelId,
  loadStatus,
  lockedReason,
}: {
  spaceId: string;
  /** The space's stored choice; null for the deployment default. */
  modelId: string | null;
  loadStatus: () => Promise<unknown>;
  lockedReason?: string;
}) {
  const { t } = useTranslation();
  const { data: config } = useQuery({ queryKey: ["config"], queryFn: () => api.getConfig() });
  // The ignore-pattern read already says whether the caller may change the space.
  const { patterns } = useIgnorePatterns(spaceId);
  // Undefined until the user picks, so the stored choice shows as the status reports it.
  const [picked, setPicked] = useState<string | null>();
  const [saving, setSaving] = useState(false);
  const [saved, setSaved] = useState(false);
  const [errorText, setErrorText] = useState<string | null>(null);

  if (!patterns || !config?.models?.allowed_models?.length) return null;

  const selected = picked === undefined ? modelId : picked;

  const save = async () => {
    setSaved(false);
    setErrorText(null);
    setSaving(true);
    try {
      await api.updateSpaceSettings(spaceId, { model_id: selected });
      await loadStatus();
      setPicked(undefined);
      setSaved(true);
    } catch (e: any) {
      if (e instanceof ApiError && e.isAuthz) setErrorText(e.displayMessage);
      else if (e instanceof ApiError && e.status === 400) setErrorText(t("modelSelector.notAllowed"));
      else setErrorText(busyMessage(t, e) ?? t("modelSelector.saveFailed", { message: e.message }));
    } finally {
      setSaving(false);
    }
  };

  return (
    <SpaceBetween size="s">
      <ModelSelect
        models={config.models}
        workload="summarization"
        value={selected}
        disabled={!patterns.editable}
        description={patterns.editable ? undefined : t("modelSelector.readOnly")}
        onChange={(choice) => {
          setPicked(choice);
          setSaved(false);
        }}
      />
      {errorText && <Alert type="error">{errorText}</Alert>}
      {patterns.editable && (
        <Box>
          <Button
            onClick={save}
            loading={saving}
            disabled={selected === modelId || !!lockedReason}
            disabledReason={lockedReason}
          >
            {t("modelSelector.save")}
          </Button>
        </Box>
      )}
      {saved && <StatusIndicator type="success">{t("modelSelector.saved")}</StatusIndicator>}
    </SpaceBetween>
  );
}
