import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useQuery } from "@tanstack/react-query";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import Table from "@cloudscape-design/components/table";
import { api } from "../../api/client";
import type { TrendPoint } from "../../api/history";
import { fmtWhenShort } from "./format";

const componentCount = (point: TrendPoint) =>
  Object.values(point.components_by_type).reduce((total, count) => total + count, 0);

function TrendTable({ spaceId }: { spaceId: string }) {
  const { t } = useTranslation();
  const { data: points, isPending, error } = useQuery({
    queryKey: ["spaceTrend", spaceId],
    queryFn: () => api.getSpaceTrend(spaceId),
  });

  if (error) return <Alert type="error">{t("spaceTrend.loadFailed")}</Alert>;

  return (
    <Table
      variant="embedded"
      loading={isPending}
      loadingText={t("common.statusLoading")}
      items={points ?? []}
      empty={<Box textAlign="center">{t("spaceTrend.empty")}</Box>}
      columnDefinitions={[
        { id: "time", header: t("spaceTrend.time"), cell: (point) => fmtWhenShort(point.time) ?? point.time },
        { id: "run", header: t("spaceTrend.run"), cell: (point) => t(`spaceTrend.runKind.${point.run_kind}`) },
        { id: "commit", header: t("spaceTrend.commit"), cell: (point) => point.commit?.slice(0, 7) ?? "—" },
        { id: "files", header: t("spaceTrend.files"), cell: (point) => point.files.toLocaleString() },
        { id: "lines", header: t("spaceTrend.lines"), cell: (point) => point.lines.toLocaleString() },
        { id: "components", header: t("spaceTrend.components"), cell: (point) => componentCount(point).toLocaleString() },
        { id: "calls", header: t("spaceTrend.callGraphEntries"), cell: (point) => point.call_graph_entries.toLocaleString() },
      ]}
    />
  );
}

/** How the space grew run by run. The points load once the section is opened. */
export default function TrendPanel({ spaceId }: { spaceId: string }) {
  const { t } = useTranslation();
  const [opened, setOpened] = useState(false);
  return (
    <ExpandableSection
      variant="container"
      headerText={t("spaceTrend.title")}
      onChange={({ detail }) => detail.expanded && setOpened(true)}
    >
      {opened && <TrendTable key={spaceId} spaceId={spaceId} />}
    </ExpandableSection>
  );
}
