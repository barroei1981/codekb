import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useQueryClient } from "@tanstack/react-query";
import type { FlashbarProps } from "@cloudscape-design/components/flashbar";
import { api, SpaceSummary } from "../../api/client";
import { findDuplicateSpaces, friendlyGitError } from "./gitUrl";

export type SourceType = "git" | "upload";

export interface CreateSpaceFormState {
  sourceType: SourceType;
  gitUrl: string;
  branch: string;
  gitSpaceName: string;
  spaceName: string;
  zipFile: File | null;
  summarize: boolean;
  omitLowBusinessRelevance: boolean;
  outputLanguage: { value: string };
  allowedHosts: string[] | null;
  gitDuplicates: SpaceSummary[];
  setFlash: (messages: FlashbarProps.MessageDefinition[]) => void;
}

export interface CreateSpaceSubmit {
  submitting: boolean;
  checkingDuplicates: boolean;
  duplicateMatches: SpaceSummary[];
  duplicateModalVisible: boolean;
  handleSubmit: () => Promise<void>;
  confirmDuplicate: () => Promise<void>;
  dismissDuplicate: () => void;
  uploadProgress: number | null;
}

export function useCreateSpaceSubmit({
  sourceType,
  gitUrl,
  branch,
  gitSpaceName,
  spaceName,
  zipFile,
  summarize,
  omitLowBusinessRelevance,
  outputLanguage,
  allowedHosts,
  gitDuplicates,
  setFlash,
}: CreateSpaceFormState): CreateSpaceSubmit {
  const navigate = useNavigate();
  const { t } = useTranslation();
  const queryClient = useQueryClient();
  const [submitting, setSubmitting] = useState(false);
  // Pre-submit duplicate re-check (drives the submit button spinner so the
  // fresh /spaces fetch doesn't look like a dead pause).
  const [checkingDuplicates, setCheckingDuplicates] = useState(false);
  const [uploadProgress, setUploadProgress] = useState<number | null>(null);
  // Advisory duplicate dialog: holds the matching spaces while it's open.
  const [duplicateMatches, setDuplicateMatches] = useState<SpaceSummary[]>([]);
  const [duplicateModalVisible, setDuplicateModalVisible] = useState(false);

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

  const confirmDuplicate = async () => {
    setDuplicateModalVisible(false);
    await createGitSpace();
  };

  const dismissDuplicate = () => setDuplicateModalVisible(false);

  return {
    submitting,
    checkingDuplicates,
    duplicateMatches,
    duplicateModalVisible,
    handleSubmit,
    confirmDuplicate,
    dismissDuplicate,
    uploadProgress,
  };
}
