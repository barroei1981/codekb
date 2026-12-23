import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { useQueryClient } from "@tanstack/react-query";
import type { FlashbarProps } from "@cloudscape-design/components/flashbar";
import { api, SpaceSummary } from "../../api/client";
import { findDuplicateSpaces, friendlyGitError } from "./gitUrl";
import { useEstimate, type Estimate } from "./useEstimate";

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
  confirmDuplicate: () => void;
  dismissDuplicate: () => void;
  uploadProgress: number | null;
  /** The step between submitting the form and creating the space. */
  estimate: Estimate;
  confirmEstimate: () => Promise<void>;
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
  const estimate = useEstimate();

  const showFailure = (content: string) =>
    setFlash([{ type: "error", content, dismissible: true, onDismiss: () => setFlash([]) }]);

  const estimateGitSpace = () =>
    estimate.open(() => api.startEstimate({ git_url: gitUrl, branch: branch.trim() || undefined }));

  const createGitSpace = async (estimateId?: string) => {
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
        estimate_id: estimateId,
      });
      if (!estimateId) estimate.cancel();
      // Keep the shared list current so a back-to-back second create (and other
      // pages) immediately see this new space.
      queryClient.invalidateQueries({ queryKey: ["spaces"] });
      const newSpaceId = typeof result?.space_id === "string" ? result.space_id : null;
      navigate(newSpaceId ? `/spaces/${newSpaceId}` : "/spaces");
    } catch (e: any) {
      estimate.cancel();
      showFailure(`${t("createSpace.failedToStart")} ${friendlyGitError(e.message, allowedHosts, t)}`);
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
    estimateGitSpace();
  };

  /** Sends the zip to be estimated and returns the id of the estimate it belongs to. */
  const uploadForEstimate = async () => {
    setUploadProgress(0);
    try {
      const { estimate_id, upload_url } = await api.getEstimateUploadUrl();
      setUploadProgress(30);
      await api.uploadZipToS3(upload_url, zipFile!);
      setUploadProgress(70);
      return estimate_id;
    } finally {
      setUploadProgress(null);
    }
  };

  const handleUploadSubmit = async () => {
    if (!zipFile || !spaceName.trim()) return;
    setSubmitting(true);
    let uploadedId: string | null = null;
    let uploadFailure: unknown = null;
    try {
      uploadedId = await uploadForEstimate();
    } catch (error) {
      uploadFailure = error;
    } finally {
      setSubmitting(false);
    }
    estimate.open(async () => {
      // The first attempt reports the upload that already failed; a retry uploads again.
      if (uploadFailure) {
        const failure = uploadFailure;
        uploadFailure = null;
        throw failure;
      }
      // A started upload estimate cannot be started again, so a retry sends the zip again.
      const estimateId = uploadedId ?? (await uploadForEstimate());
      uploadedId = null;
      return api.startEstimate({ estimate_id: estimateId });
    });
  };

  const createUploadSpace = async (estimateId?: string) => {
    setSubmitting(true);
    try {
      const { space_id, upload_url } = await api.getUploadUrl({
        space_name: spaceName,
        summarize,
        omit_low_business_relevance: omitLowBusinessRelevance,
      });
      // The server copies an estimated archive; without an estimate there is none to copy.
      if (!estimateId) await api.uploadZipToS3(upload_url, zipFile!);
      await api.startUploadAnalysis({
        space_id,
        space_name: spaceName,
        summarize,
        omit_low_business_relevance: omitLowBusinessRelevance,
        overview_language: outputLanguage.value,
        analysis_language: outputLanguage.value,
        estimate_id: estimateId,
      });
      if (!estimateId) estimate.cancel();
      navigate(`/spaces/${space_id}`);
    } catch (e: any) {
      estimate.cancel();
      showFailure(`${t("createSpace.failedToUpload")} ${e.message}`);
    } finally {
      setSubmitting(false);
    }
  };

  const handleSubmit = sourceType === "git" ? handleGitSubmit : handleUploadSubmit;

  const confirmEstimate = async () => {
    const createSpace = sourceType === "git" ? createGitSpace : createUploadSpace;
    // A failed estimate keeps its id, which the server must not be asked to use.
    await createSpace(estimate.result ? estimate.estimateId! : undefined);
  };

  const confirmDuplicate = () => {
    setDuplicateModalVisible(false);
    estimateGitSpace();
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
    estimate,
    confirmEstimate,
  };
}
