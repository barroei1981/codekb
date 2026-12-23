import { useTranslation } from "react-i18next";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ColumnLayout from "@cloudscape-design/components/column-layout";
import Container from "@cloudscape-design/components/container";
import ExpandableSection from "@cloudscape-design/components/expandable-section";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import CodeBlock, { languageFromPath } from "../../components/CodeBlock";
import CopyButton from "../../components/CopyButton";
import { BusinessRelevanceDetails, uniqueStrings } from "./BusinessRelevance";
import MemberReferencesPanel from "./MemberReferencesPanel";

export function ComponentDetail({ component, flowData, depsData, loading, flowLoading, depsLoading, onTraceFlow, onShowDeps, showBusinessRelevance }: {
  component: Record<string, any>; flowData: Record<string, any> | null; depsData: Record<string, any> | null;
  loading: boolean; flowLoading: boolean; depsLoading: boolean; onTraceFlow: () => void; onShowDeps: () => void;
  showBusinessRelevance?: boolean;
}) {
  const { t } = useTranslation();
  // Trace flow / dependency analysis only make sense for callable components.
  // For variables, constants, enums, etc. the backend returns an error, so
  // disable the buttons and explain why on hover.
  const CALLABLE_TYPES = ["function", "method", "constructor"];
  const isCallable = CALLABLE_TYPES.includes(String(component.type ?? "").toLowerCase());
  const nonCallableReason = component.type
    ? t("spaceDetail.nonCallable", { type: component.type })
    : t("spaceDetail.nonCallableGeneric");
  const directDependencies = uniqueStrings(depsData?.direct_dependencies);
  const dependents = uniqueStrings(depsData?.dependents);
  // UI-only labels keyed by component id. The backend attaches display_name
  // (single component) or a display_names id→label map (flow / deps). Ids stay
  // the lookup key everywhere; only the rendered label changes.
  const flowDisplayNames: Record<string, string> = flowData?.display_names ?? {};
  const depsDisplayNames: Record<string, string> = depsData?.display_names ?? {};
  const ambiguousDependencies = new Set<string>(depsData?.ambiguous_dependencies);
  const sharedNameMark = (ambiguous: boolean) => (ambiguous ? ` (${t("spaceDetail.sharedName")})` : "");
  const inferredNote = <Box color="text-body-secondary" fontSize="body-s">{t("spaceDetail.inferredLinks")}</Box>;

  return (
    <Container header={<Header variant="h2" actions={
      <SpaceBetween direction="horizontal" size="xs">
        <Button
          loading={flowLoading}
          disabled={!isCallable}
          disabledReason={!isCallable ? nonCallableReason : undefined}
          onClick={onTraceFlow}
        >
          {t("spaceDetail.traceFlow")}
        </Button>
        <Button
          loading={depsLoading}
          disabled={!isCallable}
          disabledReason={!isCallable ? nonCallableReason : undefined}
          onClick={onShowDeps}
        >
          {t("spaceDetail.showDependencies")}
        </Button>
      </SpaceBetween>}>{component.display_name ?? component.name}</Header>}>
      <SpaceBetween size="l">
        <ColumnLayout columns={3}>
          <div><Box variant="awsui-key-label">{t("spaceDetail.colType")}</Box><div>{component.type}</div></div>
          <div><Box variant="awsui-key-label">{t("spaceDetail.colLanguage")}</Box><div>{component.language}</div></div>
          <div><Box variant="awsui-key-label">{t("spaceDetail.location")}</Box><Box variant="code">{component.file_path}:{component.line_number}</Box></div>
        </ColumnLayout>
        <BusinessRelevanceDetails behavior={showBusinessRelevance ? component.business_behavior : undefined} />
        {component.attributes?.documentation && <div><Box variant="awsui-key-label">{t("spaceDetail.documentation")}</Box><Box variant="p">{component.attributes.documentation}</Box></div>}
        {component.business_behavior?.description && <div><Box variant="awsui-key-label">{t("spaceDetail.businessDescription")}</Box><Box variant="p">{component.business_behavior.description}</Box></div>}
        {component.source_code && (
          <SourceCodeViewer component={component} />
        )}
        {flowData && (
          <ExpandableSection headerText={t("spaceDetail.executionFlow", { count: flowData.flow_steps?.length ?? 0 })} defaultExpanded>
            {inferredNote}
            <div style={{ maxHeight: "400px", overflow: "auto", background: "#0f1b2a", borderRadius: "8px", padding: "16px" }}>
              <pre style={{ margin: 0, color: "#d1d5db", fontSize: "13px", fontFamily: "'Amazon Ember Mono', monospace" }}>
                {flowData.flow_steps?.map((s: any, i: number) => `${"  ".repeat(s.depth ?? 0)}${i + 1}. ${flowDisplayNames[s.caller] ?? s.caller} → ${flowDisplayNames[s.component] ?? s.component}${sharedNameMark(s.name_ambiguous)}`).join("\n") || t("spaceDetail.noFlowSteps")}
              </pre>
            </div>
          </ExpandableSection>
        )}
        {depsData && (
          <ExpandableSection headerText={t("spaceDetail.dependencies")} defaultExpanded>
            {inferredNote}
            {depsData.name_ambiguous && <StatusIndicator type="warning">{t("spaceDetail.sharedNameCallers")}</StatusIndicator>}
            <ColumnLayout columns={2}>
              <div>
                <Box variant="awsui-key-label">{t("spaceDetail.directDependencies", { count: directDependencies.length })}</Box>
                <SpaceBetween size="xxs">
                  {directDependencies.map((d: string) => <Box key={d} variant="code" fontSize="body-s">{(depsDisplayNames[d] ?? d) + sharedNameMark(ambiguousDependencies.has(d))}</Box>)}
                  {directDependencies.length === 0 && <Box color="text-body-secondary">{t("spaceDetail.none")}</Box>}
                </SpaceBetween>
              </div>
              <div>
                <Box variant="awsui-key-label">{t("spaceDetail.dependents", { count: dependents.length })}</Box>
                <SpaceBetween size="xxs">
                  {dependents.map((d: string) => <Box key={d} variant="code" fontSize="body-s">{depsDisplayNames[d] ?? d}</Box>)}
                  {dependents.length === 0 && <Box color="text-body-secondary">{t("spaceDetail.none")}</Box>}
                </SpaceBetween>
              </div>
            </ColumnLayout>
            {depsData.member_references?.length > 0 && (
              <Box padding={{ top: "s" }}>
                <MemberReferencesPanel references={depsData.member_references} displayNames={depsDisplayNames} />
              </Box>
            )}
            <Box padding={{ top: "s" }}>
              <StatusIndicator type={depsData.coupling_strength === "high" ? "error" : depsData.coupling_strength === "medium" ? "warning" : "success"}>
                {t("spaceDetail.coupling", { value: depsData.coupling_strength ?? t("spaceDetail.unknown") })}
              </StatusIndicator>
            </Box>
          </ExpandableSection>
        )}
      </SpaceBetween>
    </Container>
  );
}

function SourceCodeViewer({ component }: { component: Record<string, any> }) {
  const { t } = useTranslation();
  const source = String(component.source_code ?? "");
  const startLine = Number(component.line_number ?? 1);
  const lineCount = source ? source.split("\n").length : 0;
  const lineNumbers = Array.from({ length: lineCount }, (_, index) => startLine + index);
  const language = languageFromPath(component.file_path);

  return (
    <ExpandableSection
      headerText={t("spaceDetail.viewCode")}
      headerDescription={`${component.file_path ?? "source"}:${component.line_number ?? "?"}-${component.end_line_number ?? "?"}`}
      defaultExpanded={false}
    >
      <div className="source-viewer">
        <div className="source-viewer__toolbar">
          <Box variant="code" fontSize="body-s">{language ?? component.language ?? "text"}</Box>
          <CopyButton text={source} variant="inline-icon" label={t("spaceDetail.copyCode")} />
        </div>
        <div className="source-viewer__body">
          <pre className="source-viewer__gutter" aria-hidden="true">
            {lineNumbers.join("\n")}
          </pre>
          <CodeBlock code={source} language={language} className="source-viewer__code" />
        </div>
      </div>
    </ExpandableSection>
  );
}
