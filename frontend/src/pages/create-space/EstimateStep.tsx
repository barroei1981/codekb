import type { TFunction } from "i18next";
import { useTranslation } from "react-i18next";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import KeyValuePairs from "@cloudscape-design/components/key-value-pairs";
import Modal from "@cloudscape-design/components/modal";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import { ApiError } from "../../api/client";
import type { EstimateResult } from "../../api/estimates";
import { formatCost } from "../../estimateCost";
import type { Estimate } from "./useEstimate";

function duration(t: TFunction, seconds: number) {
  return t("estimate.durationValue", { minutes: Math.floor(seconds / 60), seconds: seconds % 60 });
}

function EstimateFigures({ result }: { result: EstimateResult }) {
  const { t } = useTranslation();
  return (
    <SpaceBetween size="m">
      <KeyValuePairs
        columns={2}
        items={[
          { label: t("estimate.files"), value: result.files.toLocaleString() },
          { label: t("estimate.model"), value: <Box variant="code">{result.model_id}</Box> },
          { label: t("estimate.inputTokens"), value: result.estimated_input_tokens.toLocaleString() },
          { label: t("estimate.outputTokens"), value: result.estimated_output_tokens.toLocaleString() },
          { label: t("estimate.cost"), value: formatCost(result) ?? t("estimate.costNotConfigured") },
          { label: t("estimate.duration"), value: duration(t, result.estimated_seconds) },
        ]}
      />
      <div>
        <Box variant="awsui-key-label">{t("estimate.assumptions")}</Box>
        <ul>
          {result.assumptions.map((assumption) => (
            <li key={assumption}>{assumption}</li>
          ))}
        </ul>
      </div>
    </SpaceBetween>
  );
}

/** Shows what an analysis is expected to take and asks before anything is created. */
export default function EstimateStep({
  estimate,
  creating,
  onConfirm,
}: {
  estimate: Estimate;
  creating: boolean;
  onConfirm: () => void;
}) {
  const { t } = useTranslation();
  const { result, failure } = estimate;
  const busy = failure instanceof ApiError && failure.status === 429;

  return (
    <Modal
      visible={estimate.isOpen}
      onDismiss={estimate.cancel}
      header={t("estimate.title")}
      footer={
        <Box float="right">
          <SpaceBetween direction="horizontal" size="xs">
            <Button onClick={estimate.cancel} disabled={creating}>{t("estimate.cancel")}</Button>
            <Button variant="primary" disabled={!result} loading={creating} onClick={onConfirm}>
              {t("estimate.confirm")}
            </Button>
          </SpaceBetween>
        </Box>
      }
    >
      {failure ? (
        <Alert type="error" action={<Button onClick={estimate.retry}>{t("estimate.retry")}</Button>}>
          {busy ? t("estimate.busy") : t("estimate.failed", { error: (failure as Error).message })}
        </Alert>
      ) : result ? (
        <EstimateFigures result={result} />
      ) : (
        <StatusIndicator type="loading">{t("estimate.running")}</StatusIndicator>
      )}
    </Modal>
  );
}
