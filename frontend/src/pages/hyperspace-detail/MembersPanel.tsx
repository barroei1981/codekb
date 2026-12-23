import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Header from "@cloudscape-design/components/header";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Table from "@cloudscape-design/components/table";
import Badge from "@cloudscape-design/components/badge";
import TextFilter from "@cloudscape-design/components/text-filter";
import Pagination from "@cloudscape-design/components/pagination";
import Link from "@cloudscape-design/components/link";
import { statusIndicator } from "./status";
import { MIN_SPACES, MemberEditingState } from "./useMemberEditing";

export interface MembersPanelProps {
  editing: MemberEditingState;
  inaccessible: Set<string>;
}

export default function MembersPanel({ editing, inaccessible }: MembersPanelProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const {
    memberIds,
    memberRows,
    availableSpaces,
    memberSelection,
    setMemberSelection,
    memberFilter,
    setMemberFilter,
    memberPage,
    setMemberPage,
    addSelection,
    setAddSelection,
    addFilter,
    setAddFilter,
    addPage,
    setAddPage,
    pageSize,
    filteredMembers,
    filteredAvailable,
    memberPageItems,
    addPageItems,
    removeMembers,
    addSpaces,
    dirty,
    canSave,
    saving,
    handleSave,
    handleReset,
  } = editing;

  return (
    <SpaceBetween size="l">
      {/* Current members */}
      <Table
        selectionType="multi"
        selectedItems={memberSelection}
        onSelectionChange={({ detail }) => setMemberSelection(detail.selectedItems)}
        items={memberPageItems}
        trackBy="space_id"
        variant="container"
        empty={
          <Box textAlign="center" padding="m" color="inherit">
            {t("hyperspaceDetail.membersEmpty")}
          </Box>
        }
        header={
          <Header
            counter={`(${memberRows.length})`}
            description={t("hyperspaceDetail.membersDescription")}
            actions={
              <Button
                disabled={memberSelection.length === 0}
                onClick={() => removeMembers(memberSelection.map((m) => m.space_id))}
              >
                {t("hyperspaceDetail.removeSelected")}
              </Button>
            }
          >
            {t("hyperspaceDetail.membersHeader")}
          </Header>
        }
        filter={
          <TextFilter
            filteringText={memberFilter}
            filteringPlaceholder={t("hyperspaceDetail.findMembersPlaceholder")}
            onChange={({ detail }) => {
              setMemberFilter(detail.filteringText);
              setMemberPage(1);
            }}
          />
        }
        pagination={
          <Pagination
            currentPageIndex={memberPage}
            pagesCount={Math.max(1, Math.ceil(filteredMembers.length / pageSize))}
            ariaLabels={{ nextPageLabel: t("hyperspaceDetail.pageNext"), previousPageLabel: t("hyperspaceDetail.pagePrevious"), pageLabel: (n) => t("hyperspaceDetail.pageLabel", { page: n }) }}
            onChange={({ detail }) => setMemberPage(detail.currentPageIndex)}
          />
        }
        columnDefinitions={[
          {
            id: "name",
            header: t("hyperspaceDetail.colName"),
            cell: (m) => {
              // Not a link when the space is gone or the caller can't read it —
              // following it would only land on a not-found / access-denied page.
              const unclickable =
                m.status === "MISSING" ||
                m.status === "NOT_FOUND" ||
                inaccessible.has(m.space_id);
              return (
                <div>
                  {unclickable ? (
                    <Box fontWeight="bold">{m.space_name || m.space_id}</Box>
                  ) : (
                    <Link
                      fontSize="body-m"
                      onFollow={(e) => { e.preventDefault(); navigate(`/spaces/${m.space_id}`); }}
                      href={`/spaces/${m.space_id}`}
                    >
                      <b>{m.space_name || m.space_id}</b>
                    </Link>
                  )}
                  <div style={{ fontSize: 11, color: "#687078", marginTop: 2 }}>{m.space_id}</div>
                </div>
              );
            },
          },
          { id: "status", header: t("hyperspaceDetail.colStatus"), cell: (m) => statusIndicator(m.status, t) },
          {
            id: "access",
            header: t("hyperspaceDetail.colAccess"),
            cell: (m) =>
              m.status === "MISSING" || m.status === "NOT_FOUND" ? (
                "—"
              ) : inaccessible.has(m.space_id) ? (
                <StatusIndicator type="warning">{t("hyperspaceDetail.accessNo")}</StatusIndicator>
              ) : (
                <StatusIndicator type="success">{t("hyperspaceDetail.accessYes")}</StatusIndicator>
              ),
          },
          { id: "components", header: t("hyperspaceDetail.colComponents"), cell: (m) => m.component_count ?? "—" },
          {
            id: "languages",
            header: t("hyperspaceDetail.colLanguages"),
            cell: (m) =>
              m.languages && m.languages.length > 0 ? (
                <SpaceBetween direction="horizontal" size="xxs">
                  {m.languages.map((l) => (
                    <Badge key={l} color="blue">
                      {l}
                    </Badge>
                  ))}
                </SpaceBetween>
              ) : (
                "—"
              ),
          },
          {
            id: "actions",
            header: "",
            cell: (m) => (
              <Button variant="inline-link" onClick={() => removeMembers([m.space_id])}>
                {t("hyperspaceDetail.remove")}
              </Button>
            ),
          },
        ]}
      />

      {/* Add spaces */}
      <Table
        selectionType="multi"
        selectedItems={addSelection}
        onSelectionChange={({ detail }) => setAddSelection(detail.selectedItems)}
        items={addPageItems}
        trackBy="space_id"
        variant="container"
        empty={
          <Box textAlign="center" padding="m" color="inherit">
            {t("hyperspaceDetail.availableEmpty")}
          </Box>
        }
        header={
          <Header
            counter={`(${availableSpaces.length})`}
            description={t("hyperspaceDetail.availableDescription")}
            actions={
              <Button
                disabled={addSelection.length === 0}
                onClick={() => addSpaces(addSelection)}
              >
                {t("hyperspaceDetail.addSelected")}
              </Button>
            }
          >
            {t("hyperspaceDetail.addSpaces")}
          </Header>
        }
        filter={
          <TextFilter
            filteringText={addFilter}
            filteringPlaceholder={t("hyperspaceDetail.findToAddPlaceholder")}
            onChange={({ detail }) => {
              setAddFilter(detail.filteringText);
              setAddPage(1);
            }}
          />
        }
        pagination={
          <Pagination
            currentPageIndex={addPage}
            pagesCount={Math.max(1, Math.ceil(filteredAvailable.length / pageSize))}
            ariaLabels={{ nextPageLabel: t("hyperspaceDetail.pageNext"), previousPageLabel: t("hyperspaceDetail.pagePrevious"), pageLabel: (n) => t("hyperspaceDetail.pageLabel", { page: n }) }}
            onChange={({ detail }) => setAddPage(detail.currentPageIndex)}
          />
        }
        columnDefinitions={[
          {
            id: "name",
            header: t("hyperspaceDetail.colName"),
            cell: (s) => (
              <div>
                <Box fontWeight="bold">{s.space_name || s.space_id}</Box>
                <div style={{ fontSize: 11, color: "#687078", marginTop: 2 }}>{s.space_id}</div>
              </div>
            ),
          },
          { id: "components", header: t("hyperspaceDetail.colComponents"), cell: (s) => s.component_count ?? "—" },
          {
            id: "languages",
            header: t("hyperspaceDetail.colLanguages"),
            cell: (s) =>
              s.languages && s.languages.length > 0 ? (
                <SpaceBetween direction="horizontal" size="xxs">
                  {s.languages.map((l) => (
                    <Badge key={l} color="blue">
                      {l}
                    </Badge>
                  ))}
                </SpaceBetween>
              ) : (
                "—"
              ),
          },
          {
            id: "actions",
            header: "",
            cell: (s) => (
              <Button variant="inline-link" onClick={() => addSpaces([s])}>
                {t("hyperspaceDetail.add")}
              </Button>
            ),
          },
        ]}
      />

      {/* Sticky-ish save bar */}
      <Box>
        <SpaceBetween direction="horizontal" size="xs">
          <Button variant="primary" loading={saving} disabled={!canSave} onClick={handleSave}>
            {t("hyperspaceDetail.saveChanges")}
          </Button>
          <Button disabled={!dirty || saving} onClick={handleReset}>
            {t("hyperspaceDetail.discardChanges")}
          </Button>
          {dirty && memberIds.length < MIN_SPACES && (
            <Box color="text-status-error" padding={{ top: "xxs" }}>
              {t("hyperspaceDetail.minSpaces", { min: MIN_SPACES })}
            </Box>
          )}
        </SpaceBetween>
      </Box>
    </SpaceBetween>
  );
}
