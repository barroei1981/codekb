import { useState } from "react";
import { useTranslation } from "react-i18next";
import { useInfiniteQuery } from "@tanstack/react-query";
import Alert from "@cloudscape-design/components/alert";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import DatePicker from "@cloudscape-design/components/date-picker";
import Form from "@cloudscape-design/components/form";
import FormField from "@cloudscape-design/components/form-field";
import Grid from "@cloudscape-design/components/grid";
import Header from "@cloudscape-design/components/header";
import Input from "@cloudscape-design/components/input";
import Select from "@cloudscape-design/components/select";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator, { StatusIndicatorProps } from "@cloudscape-design/components/status-indicator";
import Table from "@cloudscape-design/components/table";
import { api, ApiError } from "../api/client";
import type { AuditEntry, AuditFilters } from "../api/audit";

// The server refuses an action outside its own list (service/audit_log.py ACTIONS).
const AUDIT_ACTIONS = [
  "space.change",
  "space.create",
  "space.upload_create",
  "space.refresh",
  "space.stop",
  "space.delete",
  "space.overview",
  "space.settings.language",
  "space.settings.ignore_patterns",
  "space.settings.model",
  "space.schedule.set",
  "space.schedule.remove",
  "space.webhook.rotate",
  "space.webhook.refresh",
  "hyperspace.create",
  "hyperspace.update",
  "hyperspace.delete",
  "hyperspace.overview",
  "hyperspace.proposal.accept",
  "hyperspace.proposal.dismiss",
  "chats.purge",
  "audit.read",
];

const OUTCOME_TYPES: Record<AuditEntry["outcome"], StatusIndicatorProps.Type> = {
  allowed: "info",
  denied: "warning",
  succeeded: "success",
  failed: "error",
};

const NO_DRAFT = { space: "", user: "", action: "", from: "", to: "" };

/** The chosen days as whole UTC days. */
const toFilters = ({ from, to, ...rest }: typeof NO_DRAFT): AuditFilters => ({
  ...rest,
  from: from && `${from}T00:00:00Z`,
  to: to && `${to}T23:59:59Z`,
});

export default function Audit() {
  const { t, i18n } = useTranslation();
  const [draft, setDraft] = useState(NO_DRAFT);
  const [applied, setApplied] = useState<AuditFilters>({});
  const change = (field: keyof typeof NO_DRAFT) => (value: string) => setDraft((prev) => ({ ...prev, [field]: value }));

  const { data, error, isFetching, isFetchingNextPage, hasNextPage, fetchNextPage, refetch } = useInfiniteQuery({
    queryKey: ["audit", applied],
    queryFn: ({ pageParam }) => api.listAudit({ ...applied, cursor: pageParam }),
    initialPageParam: undefined as string | undefined,
    getNextPageParam: (page) => page.next_cursor ?? undefined,
  });

  const header = (
    <Header variant="h1" description={t("audit.description")}>
      {t("audit.title")}
    </Header>
  );

  if (error instanceof ApiError && error.status === 403) {
    return (
      <SpaceBetween size="l">
        {header}
        <Alert type="error">{t("audit.accessDenied")}</Alert>
      </SpaceBetween>
    );
  }

  const actionOptions = [
    { value: "", label: t("audit.anyAction") },
    ...AUDIT_ACTIONS.map((action) => ({ value: action, label: action })),
  ];

  const datePicker = (field: "from" | "to") => (
    <DatePicker
      value={draft[field]}
      onChange={({ detail }) => change(field)(detail.value)}
      locale={i18n.language}
      placeholder="YYYY/MM/DD"
      openCalendarAriaLabel={() => t(field === "from" ? "audit.filterFrom" : "audit.filterTo")}
    />
  );

  return (
    <SpaceBetween size="l">
      {header}
      <form
        onSubmit={(event) => {
          event.preventDefault();
          const next = toFilters(draft);
          // The same filters again still ask the server again.
          if (JSON.stringify(next) === JSON.stringify(applied)) void refetch();
          else setApplied(next);
        }}
      >
        <Form actions={<Button formAction="submit" variant="primary">{t("audit.apply")}</Button>}>
          <Grid gridDefinition={[{ colspan: 3 }, { colspan: 3 }, { colspan: 2 }, { colspan: 2 }, { colspan: 2 }]}>
            <FormField label={t("audit.filterSpace")}>
              <Input value={draft.space} onChange={({ detail }) => change("space")(detail.value)} />
            </FormField>
            <FormField label={t("audit.filterUser")}>
              <Input value={draft.user} onChange={({ detail }) => change("user")(detail.value)} />
            </FormField>
            <FormField label={t("audit.filterAction")}>
              <Select
                selectedOption={actionOptions.find((option) => option.value === draft.action)!}
                options={actionOptions}
                onChange={({ detail }) => change("action")(detail.selectedOption.value!)}
              />
            </FormField>
            <FormField label={t("audit.filterFrom")}>{datePicker("from")}</FormField>
            <FormField label={t("audit.filterTo")}>{datePicker("to")}</FormField>
          </Grid>
        </Form>
      </form>

      {error && (
        <Alert type="error" header={t("audit.loadError")}>
          {error.message}
        </Alert>
      )}

      <Table
        items={data?.pages.flatMap((page) => page.entries) ?? []}
        loading={isFetching && !isFetchingNextPage}
        loadingText={t("common.statusLoading")}
        trackBy="entry_id"
        wrapLines
        empty={<Box textAlign="center">{t("audit.empty")}</Box>}
        columnDefinitions={[
          { id: "time", header: t("audit.colTime"), cell: (entry) => new Date(entry.time).toLocaleString(i18n.language) },
          { id: "user", header: t("audit.colUser"), cell: (entry) => entry.actor.subject },
          { id: "action", header: t("audit.colAction"), cell: (entry) => entry.action },
          { id: "object", header: t("audit.colObject"), cell: (entry) => `${entry.object.type} ${entry.object.id}` },
          {
            id: "outcome",
            header: t("audit.colOutcome"),
            cell: (entry) => (
              <StatusIndicator type={OUTCOME_TYPES[entry.outcome]}>{t(`audit.outcome.${entry.outcome}`)}</StatusIndicator>
            ),
          },
          { id: "request", header: t("audit.colRequest"), cell: (entry) => entry.request_id ?? "—" },
        ]}
        footer={
          hasNextPage ? (
            <Box textAlign="center">
              <Button loading={isFetchingNextPage} onClick={() => void fetchNextPage()}>
                {t("audit.loadMore")}
              </Button>
            </Box>
          ) : undefined
        }
      />
    </SpaceBetween>
  );
}
