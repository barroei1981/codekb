import { useTranslation } from "react-i18next";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Header from "@cloudscape-design/components/header";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import Input from "@cloudscape-design/components/input";
import Table from "@cloudscape-design/components/table";
import { BusinessRelevanceSummary } from "./BusinessRelevance";
import { ComponentDetail } from "./ComponentDetail";
import type { ComponentExplorerState } from "./useComponentExplorer";

interface SemanticSearchTabProps {
  explorer: ComponentExplorerState;
  showBusinessRelevance: boolean;
}

export default function SemanticSearchTab({ explorer, showBusinessRelevance }: SemanticSearchTabProps) {
  const { t } = useTranslation();
  const {
    semanticQuery,
    setSemanticQuery,
    semanticTopK,
    setSemanticTopK,
    semanticTopKTouched,
    semanticResults,
    searchedSemanticQuery,
    semanticLoading,
    semanticDetail,
    semanticFlow,
    semanticDeps,
    semanticDetailLoading,
    semanticFlowLoading,
    semanticDepsLoading,
    semanticDetailRef,
    handleSemanticSearch,
    handleSelectSemantic,
    handleTraceSemanticFlow,
    handleShowSemanticDeps,
  } = explorer;
  return (
    <SpaceBetween size="l">
    <Table loading={semanticLoading} loadingText={t("spaceDetail.searchingVectors")} items={semanticResults} trackBy="key" wrapLines
      empty={<Box textAlign="center" padding="l" color="inherit">
        {searchedSemanticQuery === null ? t("spaceDetail.emptyVectors")
          : t("spaceDetail.emptyVectorsNoResults", { query: searchedSemanticQuery })}
      </Box>}
      header={<Header counter={`(${semanticResults.length})`}>{t("spaceDetail.semanticResults")}</Header>}
      filter={
        <div style={{ display: "flex", gap: "8px", alignItems: "center" }}>
          <div style={{ flex: 1 }}>
            <Input value={semanticQuery} onChange={({ detail }) => setSemanticQuery(detail.value)}
              placeholder={t("spaceDetail.queryPlaceholder")} type="search"
              onKeyDown={({ detail }) => { if (detail.key === "Enter") handleSemanticSearch(); }} />
          </div>
          <div style={{ minWidth: "80px", display: "flex", alignItems: "center", gap: "4px" }}>
            <Box variant="awsui-key-label" fontSize="body-s">{t("spaceDetail.topK")}</Box>
            <Input value={semanticTopK} onChange={({ detail }) => { semanticTopKTouched.current = true; setSemanticTopK(detail.value); }}
              type="number" inputMode="numeric" ariaLabel={t("spaceDetail.topK")} />
          </div>
          <Button loading={semanticLoading} onClick={handleSemanticSearch}>{t("spaceDetail.searchVectors")}</Button>
        </div>
      }
      columnDefinitions={[
        { id: "key", header: t("spaceDetail.colComponent"), cell: (item) => {
          const name = item.key ?? "";
          return <Button variant="inline-link" onClick={() => handleSelectSemantic(name)}>{item.display_name ?? name}</Button>;
        }},
        { id: "type", header: t("spaceDetail.colType"), cell: (item) => item.metadata?.type ?? "—" },
        { id: "space", header: t("spaceDetail.colSpace"), cell: (item) => item.metadata?.space_id ?? "—" },
        ...(showBusinessRelevance ? [{ id: "relevance", header: t("spaceDetail.businessRelevance"), cell: (item: Record<string, any>) => <BusinessRelevanceSummary behavior={item.metadata} /> }] : []),
        { id: "description", header: t("spaceDetail.colDescription"), cell: (item) => { const d = item.metadata?.description ?? ""; return <Box variant="p" fontSize="body-s">{d}</Box>; } },
      ]} />
      {semanticDetail && (
        <div ref={semanticDetailRef}>
        <ComponentDetail component={semanticDetail} flowData={semanticFlow} depsData={semanticDeps}
          loading={semanticDetailLoading} flowLoading={semanticFlowLoading} depsLoading={semanticDepsLoading}
          onTraceFlow={handleTraceSemanticFlow} onShowDeps={handleShowSemanticDeps}
          showBusinessRelevance={showBusinessRelevance} />
        </div>
      )}
    </SpaceBetween>
  );
}
