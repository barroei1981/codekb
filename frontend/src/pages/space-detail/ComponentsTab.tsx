import { useTranslation } from "react-i18next";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Header from "@cloudscape-design/components/header";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Input from "@cloudscape-design/components/input";
import Select from "@cloudscape-design/components/select";
import Table from "@cloudscape-design/components/table";
import { BusinessRelevanceSummary } from "./BusinessRelevance";
import { ComponentDetail } from "./ComponentDetail";
import { TYPE_OPTIONS, type ComponentExplorerState } from "./useComponentExplorer";

interface ComponentsTabProps {
  explorer: ComponentExplorerState;
  showBusinessRelevance: boolean;
}

export default function ComponentsTab({ explorer, showBusinessRelevance }: ComponentsTabProps) {
  const { t } = useTranslation();
  const {
    searchPattern,
    setSearchPattern,
    typeFilter,
    setTypeFilter,
    components,
    searchedPattern,
    compLoading,
    syntacticDetail,
    syntacticFlow,
    syntacticDeps,
    syntacticDetailLoading,
    syntacticFlowLoading,
    syntacticDepsLoading,
    syntacticDetailRef,
    handleComponentSearch,
    handleSelectSyntactic,
    handleTraceSyntacticFlow,
    handleShowSyntacticDeps,
  } = explorer;
  const typeOptions = TYPE_OPTIONS.map((o) => ({ label: t(o.labelKey), value: o.value }));
  return (
    <SpaceBetween size="l">
      <Table loading={compLoading} loadingText={t("spaceDetail.searching")} items={components} trackBy="id"
        empty={<Box textAlign="center" padding="l" color="inherit">
          {searchedPattern === null ? t("spaceDetail.emptyComponents")
            : searchedPattern ? t("spaceDetail.emptyComponentsNoMatch", { pattern: searchedPattern }) : t("spaceDetail.emptyComponentsNone")}
        </Box>}
        header={<Header counter={`(${components.length})`}>{t("spaceDetail.syntacticResults")}</Header>}
        filter={
          <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
            <div style={{ flex: 1 }}>
              <Input value={searchPattern} onChange={({ detail }) => setSearchPattern(detail.value)}
                placeholder={t("spaceDetail.patternPlaceholder")} type="search"
                onKeyDown={({ detail }) => { if (detail.key === "Enter") handleComponentSearch(); }} />
            </div>
            <div style={{ minWidth: "160px" }}>
              <Select selectedOption={typeOptions.find((o) => o.value === typeFilter.value) ?? typeOptions[0]} onChange={({ detail }) => setTypeFilter(detail.selectedOption as any)} options={typeOptions} />
            </div>
            <Button loading={compLoading} onClick={handleComponentSearch}>{t("spaceDetail.search")}</Button>
          </div>
        }
        columnDefinitions={[
          { id: "name", header: t("spaceDetail.colName"), cell: (item) => <Button variant="inline-link" onClick={() => handleSelectSyntactic(item.name)}>{item.display_name ?? item.name}</Button>, sortingField: "name" },
          { id: "type", header: t("spaceDetail.colType"), cell: (item) => item.type },
          { id: "language", header: t("spaceDetail.colLanguage"), cell: (item) => item.language },
          ...(showBusinessRelevance ? [{ id: "relevance", header: t("spaceDetail.businessRelevance"), cell: (item: Record<string, any>) => <BusinessRelevanceSummary behavior={item.business_behavior} /> }] : []),
          { id: "file", header: t("spaceDetail.colFile"), cell: (item) => <Box variant="code" fontSize="body-s">{item.file_path}</Box> },
          { id: "lines", header: t("spaceDetail.colLines"), cell: (item) => `${item.line_number}–${item.end_line_number}` },
        ]} />
      {syntacticDetail && (
        <div ref={syntacticDetailRef}>
        <ComponentDetail component={syntacticDetail} flowData={syntacticFlow} depsData={syntacticDeps}
          loading={syntacticDetailLoading} flowLoading={syntacticFlowLoading} depsLoading={syntacticDepsLoading}
          onTraceFlow={handleTraceSyntacticFlow} onShowDeps={handleShowSyntacticDeps}
          showBusinessRelevance={showBusinessRelevance} />
        </div>
      )}
    </SpaceBetween>
  );
}
