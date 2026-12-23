import { useTranslation } from "react-i18next";
import FormField from "@cloudscape-design/components/form-field";
import Select from "@cloudscape-design/components/select";
import type { ModelsConfig } from "../api/client";

const DEPLOYMENT_DEFAULT = "__deployment_default__";

/** A choice from the deployment's allowed models; null stands for the deployment default. */
export default function ModelSelect({
  models,
  workload,
  value,
  onChange,
  disabled,
  description,
}: {
  models: ModelsConfig;
  /** The workload whose configured model is the deployment default. */
  workload: string;
  value: string | null;
  onChange: (modelId: string | null) => void;
  disabled?: boolean;
  description?: string;
}) {
  const { t } = useTranslation();
  const allowed = models.allowed_models ?? [];
  const configured = models.workloads.find((entry) => entry.workload === workload);
  const options = [
    {
      value: DEPLOYMENT_DEFAULT,
      label: t("modelSelector.deploymentDefault", { model: configured?.default_model ?? "—" }),
    },
    ...allowed.map((modelId) => ({ value: modelId, label: modelId })),
  ];
  return (
    <FormField
      label={t("modelSelector.label")}
      description={description}
      errorText={value !== null && !allowed.includes(value) ? t("modelSelector.notAllowed") : undefined}
    >
      <Select
        selectedOption={options.find((option) => option.value === (value ?? DEPLOYMENT_DEFAULT)) ?? { value: value!, label: value! }}
        options={options}
        disabled={disabled}
        onChange={({ detail }) => {
          const picked = detail.selectedOption.value!;
          onChange(picked === DEPLOYMENT_DEFAULT ? null : picked);
        }}
      />
    </FormField>
  );
}
