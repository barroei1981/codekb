import { useState } from "react";
import { useTranslation } from "react-i18next";
import ButtonDropdown from "@cloudscape-design/components/button-dropdown";
import { api, ApiError } from "../../api/client";
import type { ExportFormat } from "../../api/history";

function saveFile(content: Blob, fileName: string) {
  const url = URL.createObjectURL(content);
  const link = document.createElement("a");
  link.href = url;
  link.download = fileName;
  link.click();
  URL.revokeObjectURL(url);
}

export default function ExportMenu({ spaceId, showError }: { spaceId: string; showError: (message: string) => void }) {
  const { t } = useTranslation();
  const [downloading, setDownloading] = useState(false);

  const download = async (format: ExportFormat) => {
    setDownloading(true);
    try {
      // The same name the server's Content-Disposition gives the file.
      saveFile(await api.exportSpace(spaceId, format), `${spaceId}.codekb.${format}`);
    } catch (e: any) {
      if (e instanceof ApiError && e.isAuthz) showError(e.displayMessage);
      else if (e instanceof ApiError && e.status === 409) showError(t("spaceExport.notReady"));
      else showError(t("spaceExport.failed"));
    } finally {
      setDownloading(false);
    }
  };

  return (
    <ButtonDropdown
      loading={downloading}
      items={[
        { id: "json", text: t("spaceExport.json") },
        { id: "md", text: t("spaceExport.markdown") },
      ]}
      onItemClick={({ detail }) => void download(detail.id as ExportFormat)}
    >
      {t("spaceExport.button")}
    </ButtonDropdown>
  );
}
