import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import ReactMarkdown from "react-markdown";
import remarkGfm from "remark-gfm";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Box from "@cloudscape-design/components/box";
import Button from "@cloudscape-design/components/button";
import StatusIndicator from "@cloudscape-design/components/status-indicator";
import Spinner from "@cloudscape-design/components/spinner";
import Alert from "@cloudscape-design/components/alert";
import Link from "@cloudscape-design/components/link";
import ProgressBar from "@cloudscape-design/components/progress-bar";
import Icon from "@cloudscape-design/components/icon";
import { Hyperspace } from "../../api/client";
import MermaidBlock from "../../components/MermaidBlock";
import CopyButton from "../../components/CopyButton";
import "../../styles/markdown.css";
import { stripLeadingTitleHeading } from "./format";
import HyperspaceTokenConsumption from "./HyperspaceTokenConsumption";
import { staleReasonText } from "./status";
import type { HyperspaceOverviewState } from "./useHyperspaceOverview";

const HS_DOC_ICONS: Record<string, string> = {
  system_overview: "file",
  space_interconnections: "share",
};

export interface OverviewPanelProps {
  hyperspace: Hyperspace;
  overview: HyperspaceOverviewState;
}

export default function OverviewPanel({ hyperspace, overview }: OverviewPanelProps) {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const {
    overviewDocDefs,
    overviewDocs,
    overviewLoading,
    activeOverviewDoc,
    setActiveOverviewDoc,
    overviewSubmitting,
    setOverviewConfirmVisible,
    overviewEnabled,
    overviewGenerating,
    overviewFailed,
    staleReasons,
    isStale,
    allOverviewDocsLoaded,
    combinedOverviewMd,
    loadOverviewDoc,
  } = overview;

  return (
    <SpaceBetween size="l">
      {/* System Overview (hyperspace-level, synthesized from member Space Overviews) */}
      {overviewDocDefs.length > 0 ? (
        <SpaceBetween size="l">
          <Header
            variant="h2"
            description={t("hyperspaceDetail.overviewDescription")}
            actions={
              <SpaceBetween direction="horizontal" size="xs">
                <CopyButton
                  variant="normal"
                  label={t("hyperspaceDetail.copyMarkdown")}
                  text={combinedOverviewMd}
                  disabled={!allOverviewDocsLoaded || overviewGenerating}
                />
                <Button
                  iconName="refresh"
                  loading={overviewGenerating}
                  disabled={!overviewEnabled || overviewGenerating}
                  disabledReason={
                    !overviewEnabled
                      ? t("hyperspaceDetail.overviewDisabled")
                      : undefined
                  }
                  onClick={() => setOverviewConfirmVisible(true)}
                >
                  {t("hyperspaceDetail.regenerate")}
                </Button>
              </SpaceBetween>
            }
          >
            {t("hyperspaceDetail.tabOverview")}
          </Header>

          {isStale && (
            <Alert type="warning" header={t("hyperspaceDetail.staleHeader")}>
              <SpaceBetween size="xs">
                <span>
                  {t("hyperspaceDetail.staleBody")}
                </span>
                <ul style={{ margin: 0, paddingLeft: 18 }}>
                  {staleReasons.map((r) => {
                    const linkable = r.reason !== "member_removed" && r.reason !== "space_missing";
                    return (
                      <li key={r.space_id}>
                        {linkable ? (
                          <Link
                            href={`/spaces/${r.space_id}?tab=overview-docs`}
                            onFollow={(e) => {
                              e.preventDefault();
                              navigate(`/spaces/${r.space_id}?tab=overview-docs`);
                            }}
                          >
                            {r.space_name || r.space_id}
                          </Link>
                        ) : (
                          <b>{r.space_name || r.space_id}</b>
                        )}
                        : {staleReasonText(r, t)}
                      </li>
                    );
                  })}
                </ul>
              </SpaceBetween>
            </Alert>
          )}

          {overviewGenerating && (
            <StatusIndicator type="in-progress">
              {t("hyperspaceDetail.regenerating")}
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
                  aria-label={t("hyperspaceDetail.viewDoc", { title: doc.title })}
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
                >
                  <SpaceBetween size="xxs">
                    <Box textAlign="center">
                      {isLoading ? (
                        <Spinner size="normal" />
                      ) : (
                        <Icon name={(HS_DOC_ICONS[doc.key] as any) ?? "file"} size="medium" />
                      )}
                    </Box>
                    <Box variant="awsui-key-label" fontSize="body-s">
                      {doc.title}
                    </Box>
                  </SpaceBetween>
                </div>
              );
            })}
          </div>

          {/* Document content */}
          {activeOverviewDoc && (
            <Container
              header={
                <Header variant="h2">
                  {overviewDocDefs.find((d) => d.key === activeOverviewDoc)?.title ?? activeOverviewDoc}
                </Header>
              }
            >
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
                <Box textAlign="center" padding="xxl">
                  <Spinner size="large" />
                </Box>
              ) : (
                <Box textAlign="center" padding="l">
                  <SpaceBetween size="s">
                    <span>{t("hyperspaceDetail.docLoadFailed")}</span>
                    <Button iconName="refresh" onClick={() => loadOverviewDoc(activeOverviewDoc)}>
                      {t("hyperspaceDetail.tryAgain")}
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
              description={t("hyperspaceDetail.generateDescription")}
              actions={
                !overviewGenerating ? (
                  <Button
                    variant="primary"
                    iconName="gen-ai"
                    loading={overviewSubmitting}
                    disabled={!overviewEnabled || overviewSubmitting}
                    disabledReason={
                      !overviewEnabled
                        ? t("hyperspaceDetail.overviewDisabled")
                        : undefined
                    }
                    onClick={() => setOverviewConfirmVisible(true)}
                  >
                    {t("hyperspaceDetail.generateOverview")}
                  </Button>
                ) : undefined
              }
            >
              {t("hyperspaceDetail.tabOverview")}
            </Header>
          }
        >
          {overviewGenerating ? (
            <SpaceBetween size="s">
              <StatusIndicator type="in-progress">
                {(() => {
                  const done = hyperspace.overview_done ?? 0;
                  const total = hyperspace.overview_total ?? 0;
                  if (total === 0 || done === 0)
                    return t("hyperspaceDetail.ensuring");
                  return t("hyperspaceDetail.generatingStep", { done, total });
                })()}
              </StatusIndicator>
              <ProgressBar
                value={hyperspace.overview_percent ?? 0}
                label={t("hyperspaceDetail.progressLabel")}
                variant="flash"
              />
              <Box color="text-body-secondary" fontSize="body-s">
                {t("hyperspaceDetail.progressNote")}
              </Box>
            </SpaceBetween>
          ) : overviewFailed ? (
            <Alert type="error" header={t("hyperspaceDetail.failedHeader")}>
              {hyperspace.overview_error ||
                t("hyperspaceDetail.failedDefault")}
            </Alert>
          ) : (
            <Box color="text-body-secondary">
              {t("hyperspaceDetail.noOverviewYet")}
            </Box>
          )}
        </Container>
      )}

      {/* Token consumption (hyperspace synthesis only) */}
      <HyperspaceTokenConsumption
        usage={hyperspace.token_usage?.hyperspace_overview}
        pricingUrl={hyperspace.pricing_url}
        model={hyperspace.bedrock_model}
        memberCount={hyperspace.space_ids.length}
      />
    </SpaceBetween>
  );
}
