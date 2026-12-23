import { useTranslation } from "react-i18next";
import type { FlashbarProps } from "@cloudscape-design/components/flashbar";
import FormField from "@cloudscape-design/components/form-field";
import Input from "@cloudscape-design/components/input";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Box from "@cloudscape-design/components/box";
import Alert from "@cloudscape-design/components/alert";
import ProgressBar from "@cloudscape-design/components/progress-bar";
import { LabelWithInfo, SupportedLanguageBadges } from "./FieldLabels";

export interface UploadSourceFormProps {
  spaceName: string;
  setSpaceName: (value: string) => void;
  zipFile: File | null;
  setZipFile: (file: File) => void;
  setFlash: (messages: FlashbarProps.MessageDefinition[]) => void;
  uploadProgress: number | null;
}

export default function UploadSourceForm({
  spaceName,
  setSpaceName,
  zipFile,
  setZipFile,
  setFlash,
  uploadProgress,
}: UploadSourceFormProps) {
  const { t } = useTranslation();

  const handleFileChange = (e: React.ChangeEvent<HTMLInputElement>) => {
    const file = e.target.files?.[0];
    if (file) {
      if (!file.name.endsWith(".zip")) {
        setFlash([
          {
            type: "error",
            content: t("createSpace.selectZip"),
            dismissible: true,
            onDismiss: () => setFlash([]),
          },
        ]);
        return;
      }
      if (file.size > 500 * 1024 * 1024) {
        setFlash([
          {
            type: "error",
            content: t("createSpace.fileTooLarge"),
            dismissible: true,
            onDismiss: () => setFlash([]),
          },
        ]);
        return;
      }
      setZipFile(file);
    }
  };

  return (
    <SpaceBetween size="l">
      <Alert type="info">
        <SpaceBetween size="xs">
          <span>{t("createSpace.analyzeLanguages")}</span>
          <SupportedLanguageBadges />
          <span>{t("createSpace.otherLanguagesSkipped")}</span>
        </SpaceBetween>
      </Alert>

      <FormField
        label={
          <LabelWithInfo
            label={t("createSpace.spaceNameLabel")}
            info={t("createSpace.uploadSpaceNameInfo")}
          />
        }
        description={t("createSpace.uploadSpaceNameDescription")}
        constraintText={t("createSpace.uploadSpaceNameConstraint")}
      >
        <Input
          value={spaceName}
          onChange={({ detail }) => setSpaceName(detail.value)}
          placeholder="my-service"
        />
      </FormField>

      <FormField
        label={
          <LabelWithInfo
            label={t("createSpace.zipLabel")}
            info={t("createSpace.zipInfo")}
          />
        }
        description={t("createSpace.zipDescription")}
        constraintText={t("createSpace.zipConstraint")}
      >
        <input
          type="file"
          accept=".zip"
          onChange={handleFileChange}
          style={{ padding: "8px 0" }}
        />
        {zipFile && (
          <Box
            variant="span"
            color="text-body-secondary"
            margin={{ left: "xs" }}
          >
            {zipFile.name} ({(zipFile.size / 1024 / 1024).toFixed(1)} MB)
          </Box>
        )}
      </FormField>

      {uploadProgress !== null && (
        <ProgressBar
          value={uploadProgress}
          label={t("createSpace.uploadingLabel")}
          description={
            uploadProgress < 30
              ? t("createSpace.progressPreparing")
              : uploadProgress < 70
              ? t("createSpace.progressUploading")
              : uploadProgress < 100
              ? t("createSpace.progressStarting")
              : t("createSpace.progressDone")
          }
        />
      )}
    </SpaceBetween>
  );
}
