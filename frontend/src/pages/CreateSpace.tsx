import { useState, useEffect, useMemo } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useQuery, useQueryClient } from "@tanstack/react-query";
import Form from "@cloudscape-design/components/form";
import FormField from "@cloudscape-design/components/form-field";
import Select from "@cloudscape-design/components/select";
import Toggle from "@cloudscape-design/components/toggle";
import Button from "@cloudscape-design/components/button";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Container from "@cloudscape-design/components/container";
import Header from "@cloudscape-design/components/header";
import Box from "@cloudscape-design/components/box";
import Alert from "@cloudscape-design/components/alert";
import Link from "@cloudscape-design/components/link";
import Modal from "@cloudscape-design/components/modal";
import Flashbar, { FlashbarProps } from "@cloudscape-design/components/flashbar";
import BreadcrumbGroup from "@cloudscape-design/components/breadcrumb-group";
import Tiles from "@cloudscape-design/components/tiles";
import Badge from "@cloudscape-design/components/badge";
import DisabledTooltip from "../components/DisabledTooltip";
import { api, SpaceSummary } from "../api/client";
import {
  deriveSpaceNameFromGitUrl,
  findDuplicateSpaces,
  friendlyGitError,
} from "./create-space/gitUrl";
import GitSourceForm, { useGitSourceForm } from "./create-space/GitSourceForm";
import UploadSourceForm from "./create-space/UploadSourceForm";
import { useCreateSpaceConfig } from "./create-space/useCreateSpaceConfig";
import { DuplicateStatus, formatSpaceDate } from "./create-space/DuplicateStatus";
import {
  SUPPORTED_LANGUAGES as UI_SUPPORTED_LANGUAGES,
  DEFAULT_LANGUAGE,
  isSupportedLanguage,
  type LanguageCode,
} from "../i18n/languages";

export { deriveSpaceNameFromGitUrl, canonicalizeGitUrl } from "./create-space/gitUrl";

const LANGUAGE_OPTIONS = [
  { label: "Auto-detect (all supported languages)", value: "auto" },
  { label: "Python only", value: "python" },
  { label: "JavaScript only", value: "javascript" },
  { label: "Java only", value: "java" },
  { label: "TypeScript only", value: "typescript" },
  { label: "Kotlin only", value: "kotlin" },
  { label: "Go only", value: "go" },
  { label: "C# only", value: "csharp" },
  { label: "Rust only", value: "rust" },
  { label: "PHP only", value: "php" },
  { label: "Ruby only", value: "ruby" },
  { label: "Terraform only", value: "terraform" },
];

type SourceType = "git" | "upload";

export default function CreateSpace() {
  const navigate = useNavigate();
  const { t, i18n } = useTranslation();

  // Source type
  const [sourceType, setSourceType] = useState<SourceType>("git");

  // Upload fields
  const [spaceName, setSpaceName] = useState("");
  const [zipFile, setZipFile] = useState<File | null>(null);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);

  // Shared fields
  const [language, setLanguage] = useState(LANGUAGE_OPTIONS[0]);
  const [summarize] = useState(true);
  // Output language for the generated overview/analysis. Follows the current UI
  // language until the user picks one explicitly.
  const outputLanguageOptions = UI_SUPPORTED_LANGUAGES.map((l) => ({
    label: l.displayName,
    value: l.languageCode as LanguageCode,
  }));
  const uiLanguage = isSupportedLanguage(i18n.resolvedLanguage) ? i18n.resolvedLanguage : DEFAULT_LANGUAGE;
  const [pickedOutputLanguage, setOutputLanguage] = useState<(typeof outputLanguageOptions)[number] | null>(null);
  const outputLanguage =
    pickedOutputLanguage ?? outputLanguageOptions.find((o) => o.value === uiLanguage) ?? outputLanguageOptions[0];
  const [omitLowBusinessRelevance, setOmitLowBusinessRelevance] = useState(false);
  const [submitting, setSubmitting] = useState(false);
  // Pre-submit duplicate re-check (drives the submit button spinner so the
  // fresh /spaces fetch doesn't look like a dead pause).
  const [checkingDuplicates, setCheckingDuplicates] = useState(false);
  const [flash, setFlash] = useState<FlashbarProps.MessageDefinition[]>([]);
  const {
    infraReady,
    allowedHosts,
    zipUploadEnabled,
    allowCredsInUrl,
    connectionsEnabled,
    hasConnections,
    relevanceEnabled,
  } = useCreateSpaceConfig();
  const gitForm = useGitSourceForm({ sourceType, allowedHosts, allowCredsInUrl });
  const { gitUrl, branch, gitSpaceName, isGitValid } = gitForm;

  const queryClient = useQueryClient();
  // Existing spaces, reused from the shared ["spaces"] cache, for a live hint as
  // the user types. Always refetch on mount so returning to this form right
  // after creating a space sees the newest list rather than a stale cache. The
  // authoritative duplicate check happens at submit with a fresh fetch (below).
  const { data: existingSpaces = [] } = useQuery({
    queryKey: ["spaces"],
    queryFn: () => api.listSpaces(),
    refetchOnMount: "always",
    staleTime: 0,
  });
  // Advisory duplicate dialog: holds the matching spaces while it's open.
  const [duplicateMatches, setDuplicateMatches] = useState<SpaceSummary[]>([]);
  const [duplicateModalVisible, setDuplicateModalVisible] = useState(false);

  // The deployment can turn these options off after the user has picked them.
  useEffect(() => {
    if (!relevanceEnabled) setOmitLowBusinessRelevance(false);
  }, [relevanceEnabled]);
  useEffect(() => {
    if (!zipUploadEnabled) {
      setSourceType((prev) => (prev === "upload" ? "git" : prev));
    }
  }, [zipUploadEnabled]);

  // Live hint from the (mount-refreshed) cache as the user types. Advisory only;
  // the authoritative check runs against a fresh fetch at submit.
  const gitDuplicates = useMemo(
    () => (sourceType === "git" ? findDuplicateSpaces(existingSpaces, gitUrl) : []),
    [sourceType, gitUrl, existingSpaces]
  );

  // The actual create call, shared by the normal submit and the modal's
  // "Create anyway" action.
  const createGitSpace = async () => {
    setSubmitting(true);
    try {
      const result = await api.createSpace({
        git_url: gitUrl,
        branch: branch.trim() || undefined,
        space_name: gitSpaceName.trim() || undefined,
        summarize,
        omit_low_business_relevance: omitLowBusinessRelevance,
        overview_language: outputLanguage.value,
        analysis_language: outputLanguage.value,
      });
      // Keep the shared list current so a back-to-back second create (and other
      // pages) immediately see this new space.
      queryClient.invalidateQueries({ queryKey: ["spaces"] });
      const newSpaceId = typeof result?.space_id === "string" ? result.space_id : null;
      navigate(newSpaceId ? `/spaces/${newSpaceId}` : "/spaces");
    } catch (e: any) {
      setFlash([
        {
          type: "error",
          content: `${t("createSpace.failedToStart")} ${friendlyGitError(e.message, allowedHosts, t)}`,
          dismissible: true,
          onDismiss: () => setFlash([]),
        },
      ]);
    } finally {
      setSubmitting(false);
    }
  };

  const handleGitSubmit = async () => {
    // Re-check against the latest server state at click time (another user may
    // have indexed this repo since the form loaded). The button shows a spinner
    // meanwhile, so the fetch isn't a dead pause. On any failure we fall back to
    // the cached hint rather than blocking creation.
    setCheckingDuplicates(true);
    let matches = gitDuplicates;
    try {
      const latest = await api.listSpaces();
      queryClient.setQueryData(["spaces"], latest);
      matches = findDuplicateSpaces(latest, gitUrl);
    } catch {
      // keep the cached-memo fallback
    } finally {
      setCheckingDuplicates(false);
    }
    if (matches.length > 0) {
      setDuplicateMatches(matches);
      setDuplicateModalVisible(true);
      return;
    }
    await createGitSpace();
  };

  const handleUploadSubmit = async () => {
    if (!zipFile || !spaceName.trim()) return;
    setSubmitting(true);
    setUploadProgress(0);
    try {
      // 1. Get presigned URL
      const { space_id, upload_url } = await api.getUploadUrl({
        space_name: spaceName,
        summarize,
        omit_low_business_relevance: omitLowBusinessRelevance,
      });

      // 2. Upload zip to S3
      setUploadProgress(30);
      await api.uploadZipToS3(upload_url, zipFile);
      setUploadProgress(70);

      // 3. Trigger analysis
      await api.startUploadAnalysis({
        space_id,
        space_name: spaceName,
        summarize,
        omit_low_business_relevance: omitLowBusinessRelevance,
        overview_language: outputLanguage.value,
        analysis_language: outputLanguage.value,
      });
      setUploadProgress(100);
      navigate(`/spaces/${space_id}`);
    } catch (e: any) {
      setFlash([
        {
          type: "error",
          content: `${t("createSpace.failedToUpload")} ${e.message}`,
          dismissible: true,
          onDismiss: () => setFlash([]),
        },
      ]);
    } finally {
      setSubmitting(false);
      setUploadProgress(null);
    }
  };

  const handleSubmit = sourceType === "git" ? handleGitSubmit : handleUploadSubmit;

  const isUploadValid = spaceName.trim().length > 0 && zipFile !== null;
  const isValid = sourceType === "git" ? isGitValid : isUploadValid;

  return (
    <SpaceBetween size="l">
      <BreadcrumbGroup
        items={[
          { text: t("common.breadcrumbRoot"), href: "/" },
          { text: t("nav.spaces"), href: "/spaces" },
          { text: t("createSpace.newSpace"), href: "/create" },
        ]}
        onFollow={(e) => {
          e.preventDefault();
          navigate(e.detail.href);
        }}
      />
      <Flashbar items={flash} />

      <Modal
        visible={duplicateModalVisible}
        onDismiss={() => setDuplicateModalVisible(false)}
        header={t("createSpace.dupHeader")}
        footer={
          <Box float="right">
            <SpaceBetween direction="horizontal" size="xs">
              {/* Create-anyway is the understated outlined button; Cancel is
                  the emphasized primary, making the safe action the default. */}
              <Button
                variant="normal"
                loading={submitting}
                onClick={() => {
                  setDuplicateModalVisible(false);
                  createGitSpace();
                }}
              >
                {t("createSpace.dupCreateAnyway")}
              </Button>
              <Button variant="primary" onClick={() => setDuplicateModalVisible(false)}>
                {t("common.cancel")}
              </Button>
            </SpaceBetween>
          </Box>
        }
      >
        <SpaceBetween size="m">
          <Box variant="p">
            {duplicateMatches.length === 1
              ? t("createSpace.dupOne")
              : t("createSpace.dupMany", { count: duplicateMatches.length })}{" "}
            {t("createSpace.dupHint")}
          </Box>
          <Box variant="small">{duplicateMatches[0]?.git_url}</Box>
          <SpaceBetween size="xs">
            {duplicateMatches.map((s) => {
              const meta = [s.created_by, formatSpaceDate(s.created_at)]
                .filter(Boolean)
                .join(" · ");
              return (
                <Box key={s.space_id}>
                  <SpaceBetween direction="horizontal" size="s">
                    <DuplicateStatus status={s.status} />
                    <Link
                      onFollow={(e) => {
                        e.preventDefault();
                        navigate(`/spaces/${s.space_id}`);
                      }}
                    >
                      {s.space_id}
                    </Link>
                  </SpaceBetween>
                  {meta && <Box variant="small">{meta}</Box>}
                </Box>
              );
            })}
          </SpaceBetween>
        </SpaceBetween>
      </Modal>

      {infraReady === false && (
        <Alert type="warning" header={t("createSpace.infraHeader")}>
          {t("createSpace.infraPrefix")}{" "}
          <Link onFollow={(e) => { e.preventDefault(); navigate("/settings"); }}>{t("nav.settings")}</Link>
          {" "}{t("createSpace.infraSuffix")}
        </Alert>
      )}

      <Form
        header={
          <Header
            variant="h1"
            description={t("createSpace.pageDescription")}
          >
            {t("createSpace.newSpace")}
          </Header>
        }
        actions={
          <SpaceBetween direction="horizontal" size="xs">
            <Button variant="link" onClick={() => navigate("/spaces")}>
              {t("common.cancel")}
            </Button>
            <Button variant="primary" loading={submitting || checkingDuplicates} disabled={!isValid || infraReady === false} onClick={handleSubmit}>
              {sourceType === "upload" ? t("createSpace.uploadAndAnalyze") : t("createSpace.startAnalysis")}
            </Button>
          </SpaceBetween>
        }
      >
        <SpaceBetween size="l">
          {/* Source type selector */}
          <Container
            header={
              <Header variant="h2" description={t("createSpace.sourceDescription")}>
                {t("createSpace.sourceHeader")}
              </Header>
            }
          >
            <SpaceBetween size="l">
              <Tiles
                value={sourceType}
                onChange={({ detail }) => {
                  setSourceType(detail.value as SourceType);
                }}
                items={[
                  {
                    value: "git",
                    label: t("createSpace.tileGitLabel"),
                    description: t("createSpace.tileGitDescription"),
                  },
                  {
                    value: "upload",
                    label: t("createSpace.tileUploadLabel"),
                    description: zipUploadEnabled
                      ? t("createSpace.tileUploadDescription")
                      : t("createSpace.tileUploadDescriptionDisabled"),
                    disabled: !zipUploadEnabled,
                  },
                ]}
              />

              {sourceType === "git" && (
                <GitSourceForm
                  form={gitForm}
                  allowedHosts={allowedHosts}
                  connectionsEnabled={connectionsEnabled}
                  hasConnections={hasConnections}
                />
              )}

              {sourceType === "upload" && (
                <UploadSourceForm
                  spaceName={spaceName}
                  setSpaceName={setSpaceName}
                  zipFile={zipFile}
                  setZipFile={setZipFile}
                  setFlash={setFlash}
                  uploadProgress={uploadProgress}
                />
              )}
            </SpaceBetween>
          </Container>

          <Container
            header={
              <Header variant="h2" description={t("createSpace.optionsDescription")}>
                {t("createSpace.optionsHeader")}
              </Header>
            }
          >
            <SpaceBetween size="m">
              <FormField
                label={t("spaceForm.outputLanguageLabel")}
                description={t("spaceForm.outputLanguageDescription")}
              >
                <Select
                  selectedOption={outputLanguage}
                  onChange={({ detail }) =>
                    setOutputLanguage(
                      outputLanguageOptions.find((o) => o.value === detail.selectedOption.value) ??
                        outputLanguageOptions[0]
                    )
                  }
                  options={outputLanguageOptions}
                  ariaLabel={t("spaceForm.outputLanguageLabel")}
                />
              </FormField>
              <FormField
                label={
                  <span style={{ display: "inline-flex", alignItems: "center", gap: 8 }}>
                    <span>{t("createSpace.relevanceLabel")}</span>
                    <Badge color="blue">{t("createSpace.experimental")}</Badge>
                  </span>
                }
                description={
                  <>
                    {t("createSpace.relevancePrefix")}{" "}
                    <Link onFollow={(e) => { e.preventDefault(); navigate("/docs#business-relevance"); }}>
                      {t("createSpace.documentationLink")}
                    </Link>{t("createSpace.relevanceSuffix")}
                  </>
                }
              >
                <DisabledTooltip
                  reason={relevanceEnabled ? undefined : t("createSpace.relevanceDisabled")}
                >
                  <Toggle
                    checked={omitLowBusinessRelevance}
                    disabled={!relevanceEnabled}
                    onChange={({ detail }) => setOmitLowBusinessRelevance(detail.checked)}
                  >
                    {t("createSpace.omitToggle")}
                  </Toggle>
                </DisabledTooltip>
              </FormField>
            </SpaceBetween>
          </Container>

        </SpaceBetween>
      </Form>
    </SpaceBetween>
  );
}