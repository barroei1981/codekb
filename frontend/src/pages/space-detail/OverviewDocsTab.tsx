import { useTranslation } from "react-i18next";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import ButtonDropdown from "@cloudscape-design/components/button-dropdown";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Spinner from "@cloudscape-design/components/spinner";
import ProgressBar from "@cloudscape-design/components/progress-bar";
import Icon from "@cloudscape-design/components/icon";
import type { AnalysisStatus } from "../../api/client";
import MermaidBlock from "../../components/MermaidBlock";
import CopyButton from "../../components/CopyButton";
import "../../styles/markdown.css";
import { stripLeadingTitleHeading } from "./format";
import type { OverviewDocsState } from "./useOverviewDocs";

const DOC_ICONS: Record<string, string> = {
  business_overview: "contact",
  application_architecture: "share",
  technology_stack: "settings",
  deployment_architecture: "upload-download",
};

interface OverviewDocsTabProps {
  overview: OverviewDocsState;
  status: AnalysisStatus | null;
  overviewEnabled: boolean;
  isRefreshing: boolean;
  lockedReason?: string;
}

export default function OverviewDocsTab({ overview, status, overviewEnabled, isRefreshing, lockedReason }: OverviewDocsTabProps) {
  const { t } = useTranslation();
  const {
    overviewDocs,
    overviewLoading,
    activeOverviewDoc,
    setActiveOverviewDoc,
    overviewSubmitting,
    overviewDocDefs,
    overviewGenerating,
    allOverviewDocsLoaded,
    combinedOverviewMd,
    generateLanguageItems,
    overviewLanguageItems,
    loadOverviewDoc,
    generateOverview,
  } = overview;
  return overviewDocDefs.length > 0 ? (
    <SpaceBetween size="l">
      <Header
        variant="h2"
        description={t("spaceDetail.overviewDesc")}
        actions={
          <SpaceBetween direction="horizontal" size="xs">
            <CopyButton
              variant="normal"
              label={t("spaceDetail.copyAsMarkdown")}
              text={combinedOverviewMd}
              disabled={!allOverviewDocsLoaded || overviewGenerating}
            />
            <ButtonDropdown
              items={overviewLanguageItems}
              loading={overviewGenerating}
              disabled={!overviewEnabled || overviewGenerating || isRefreshing || !!lockedReason}
              disabledReason={
                !overviewEnabled
                  ? t("spaceDetail.overviewDisabled")
                  : lockedReason
              }
              ariaLabel={t("spaceDetail.overviewLanguageLabel")}
              expandToViewport
              onItemClick={({ detail }) => void generateOverview(detail.id)}
            >
              {t("spaceDetail.regenerate")}
            </ButtonDropdown>
          </SpaceBetween>
        }
      >
        {t("spaceDetail.spaceOverview")}
      </Header>
      {overviewGenerating && (
        <StatusIndicator type="in-progress">
          {t("spaceDetail.regeneratingStatus")}
        </StatusIndicator>
      )}
      {/* Nav card row */}
      <div style={{ display: "flex", gap: "8px" }}>
        {overviewDocDefs.map((doc) => {
          const isActive = activeOverviewDoc === doc.key;
          const isLoading = overviewLoading[doc.key] ?? false;
          return (
            <div
              key={doc.key}
              className="overview-card-clickable"
              role="button"
              aria-label={t("spaceDetail.viewDoc", { title: doc.title })}
              title={doc.title}
              tabIndex={0}
              onClick={() => {
                if (!overviewDocs[doc.key]) loadOverviewDoc(doc.key);
                setActiveOverviewDoc(doc.key);
              }}
              onKeyDown={(e) => {
                if (e.key === "Enter" || e.key === " ") {
                  e.preventDefault();
                  if (!overviewDocs[doc.key]) loadOverviewDoc(doc.key);
                  setActiveOverviewDoc(doc.key);
                }
              }}
              style={{
                flex: 1,
                padding: "12px 8px",
                borderRadius: "8px",
                border: isActive
                  ? "2px solid var(--color-border-control-focus, #0972d3)"
                  : "1px solid var(--color-border-divider-default, #e9ebed)",
                background: isActive
                  ? "var(--color-background-layout-toggle-selected-default, #e9f3ff)"
                  : "var(--color-background-container-content, #f4f4f4)",
                textAlign: "center",
                transition: "all 0.15s ease",
                boxShadow: isActive ? "0 2px 8px rgba(9,114,211,0.15)" : "0 1px 4px rgba(0,0,0,0.06)",
              }}
              onMouseEnter={(e) => {
                if (!isActive) {
                  e.currentTarget.style.boxShadow = "0 3px 10px rgba(0,0,0,0.12)";
                  e.currentTarget.style.borderColor = "var(--color-border-control-focus, #0972d3)";
                }
              }}
              onMouseLeave={(e) => {
                if (!isActive) {
                  e.currentTarget.style.boxShadow = "0 1px 4px rgba(0,0,0,0.06)";
                  e.currentTarget.style.borderColor = "var(--color-border-divider-default, #e9ebed)";
                }
              }}
            >
              <SpaceBetween size="xxs">
                <Box textAlign="center">
                  {isLoading ? <Spinner size="normal" /> : <Icon name={DOC_ICONS[doc.key] as any ?? "file"} size="medium" />}
                </Box>
                <Box variant="awsui-key-label" fontSize="body-s">{doc.title}</Box>
              </SpaceBetween>
            </div>
          );
        })}
      </div>

      {/* Document content */}
      {activeOverviewDoc && (
        <Container header={<Header variant="h2">{overviewDocDefs.find((d) => d.key === activeOverviewDoc)?.title ?? activeOverviewDoc}</Header>}>
          {overviewDocs[activeOverviewDoc] ? (
            <div className="agent-markdown">
              <ReactMarkdown
                remarkPlugins={[remarkGfm]}
                components={{
                  code({ className, children }) {
                    if (/language-mermaid/.test(className || "")) {
                      return <MermaidBlock chart={String(children).replace(/\n$/, "")} />;
                    }
                    return <code className={className}>{children}</code>;
                  },
                }}
              >
                {stripLeadingTitleHeading(overviewDocs[activeOverviewDoc])}
              </ReactMarkdown>
            </div>
          ) : overviewLoading[activeOverviewDoc] ? (
            <Box textAlign="center" padding="xxl"><Spinner size="large" /></Box>
          ) : (
            <Box textAlign="center" padding="l">
              <SpaceBetween size="s">
                <span>{t("spaceDetail.loadDocFailed")}</span>
                <Button iconName="refresh" onClick={() => loadOverviewDoc(activeOverviewDoc)}>
                  {t("spaceDetail.tryAgain")}
                </Button>
              </SpaceBetween>
            </Box>
          )}
        </Container>
      )}
    </SpaceBetween>
  ) : (
    <Container
      header={
        <Header
          variant="h2"
          description={t("spaceDetail.generateDesc")}
          actions={
            !overviewGenerating ? (
              <ButtonDropdown
                variant="primary"
                items={generateLanguageItems}
                loading={overviewSubmitting}
                disabled={!overviewEnabled || overviewSubmitting || isRefreshing || !!lockedReason}
                disabledReason={
                  !overviewEnabled
                    ? t("spaceDetail.overviewDisabled")
                    : lockedReason
                }
                ariaLabel={t("spaceDetail.overviewLanguageLabel")}
                expandToViewport
                onItemClick={({ detail }) => void generateOverview(detail.id)}
              >
                {t("spaceDetail.generateOverview")}
              </ButtonDropdown>
            ) : undefined
          }
        >
          {t("spaceDetail.spaceOverview")}
        </Header>
      }
    >
      {overviewGenerating ? (
        <SpaceBetween size="s">
          <StatusIndicator type="in-progress">
            {(() => {
              const done = status?.overview_done ?? 0;
              const total = status?.overview_total ?? 0;
              if (total === 0 || done === 0) return t("spaceDetail.exploring");
              const stepNames = ["exploration", "businessOverview", "applicationArchitecture", "technologyStack", "deploymentArchitecture"];
              const currentStep = t(`spaceDetail.overviewStep.${stepNames[Math.min(done, stepNames.length - 1)]}`);
              return t("spaceDetail.generatingStep", { step: currentStep, done, total });
            })()}
          </StatusIndicator>
          <ProgressBar
            value={status?.overview_percent ?? 0}
            label={t("spaceDetail.overviewGeneration")}
            variant="flash"
          />
          <Box color="text-body-secondary" fontSize="body-s">
            {t("spaceDetail.overviewWaitNote")}
          </Box>
        </SpaceBetween>
      ) : (
        <Box color="text-body-secondary" fontSize="body-s">
          {t("spaceDetail.overviewExplain")}
        </Box>
      )}
    </Container>
  );
}
