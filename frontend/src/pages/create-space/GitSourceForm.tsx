import { useState } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import FormField from "@cloudscape-design/components/form-field";
import Input from "@cloudscape-design/components/input";
import Autosuggest from "@cloudscape-design/components/autosuggest";
import SpaceBetween from "@cloudscape-design/components/space-between";
import Box from "@cloudscape-design/components/box";
import Alert from "@cloudscape-design/components/alert";
import Link from "@cloudscape-design/components/link";
import { api } from "../../api/client";
import {
  deriveSpaceNameFromGitUrl,
  extractGitHost,
  friendlyGitError,
  gitUrlHasEmbeddedCredentials,
  hostInAllowlist,
} from "./gitUrl";
import { LabelWithInfo, SupportedLanguageBadges } from "./FieldLabels";
import type { SourceType } from "./useCreateSpaceSubmit";

interface GitSourceFormInput {
  sourceType: SourceType;
  allowedHosts: string[] | null;
  allowCredsInUrl: boolean;
}

export interface GitSourceFormState {
  gitUrl: string;
  branch: string;
  setBranch: (value: string) => void;
  gitSpaceName: string;
  gitSpaceNameEdited: boolean;
  branchOptions: { value: string }[];
  branchesLoading: boolean;
  branchesError: string | null;
  loadedBranchesFor: string | null;
  trimmedBranch: string;
  showBranchMismatchWarning: boolean;
  gitAnalysisDisabled: boolean;
  typedHost: string | null;
  hostNotAllowed: boolean;
  gitUrlHasCredentials: boolean;
  isGitValid: boolean;
  handleGitUrlChange: (value: string) => void;
  handleGitSpaceNameChange: (value: string) => void;
  fetchBranches: () => Promise<void>;
}

export function useGitSourceForm({
  sourceType,
  allowedHosts,
  allowCredsInUrl,
}: GitSourceFormInput): GitSourceFormState {
  const { t } = useTranslation();

  // Git fields
  const [gitUrl, setGitUrl] = useState("");
  const [branch, setBranch] = useState("");
  const [gitSpaceName, setGitSpaceName] = useState("");
  // True once the user overrides the auto-derived name; clearing the field resets it.
  const [gitSpaceNameEdited, setGitSpaceNameEdited] = useState(false);

  // Branch dropdown (populated from the remote once a git URL is provided)
  const [branchOptions, setBranchOptions] = useState<{ value: string }[]>([]);
  const [branchesLoading, setBranchesLoading] = useState(false);
  const [branchesError, setBranchesError] = useState<string | null>(null);
  const [loadedBranchesFor, setLoadedBranchesFor] = useState<string | null>(null);

  const handleGitUrlChange = (value: string) => {
    setGitUrl(value);
    // The error described the old URL; the lookup only re-runs on blur.
    setBranchesError(null);
    if (!gitSpaceNameEdited) {
      setGitSpaceName(deriveSpaceNameFromGitUrl(value));
    }
  };

  const handleGitSpaceNameChange = (value: string) => {
    setGitSpaceName(value);
    setGitSpaceNameEdited(value.trim().length > 0);
  };

  const fetchBranches = async () => {
    const url = gitUrl.trim();
    if (!url || url === loadedBranchesFor) return;
    // Don't send a URL that embeds credentials unless the deployment allows it.
    if (gitUrlHasEmbeddedCredentials(url) && !allowCredsInUrl) return;
    // Skip a doomed lookup when URL analysis is off or the host isn't allowed —
    // the field-level hint/warning already explains why.
    if (allowedHosts !== null && allowedHosts.length === 0) return;
    const host = extractGitHost(url);
    if (allowedHosts && allowedHosts.length > 0 && host && !hostInAllowlist(host, allowedHosts)) return;
    setBranchesLoading(true);
    setBranchesError(null);
    try {
      const { branches, tags } = await api.getGitBranches(url);
      const options = [...branches, ...tags].map((b) => ({ value: b }));
      setBranchOptions(options);
      setLoadedBranchesFor(url);
    } catch (e: any) {
      setBranchOptions([]);
      setLoadedBranchesFor(null);
      setBranchesError(
        `${t("createSpace.branchLoadFailed")} ${friendlyGitError(e.message, allowedHosts, t)} ${t("createSpace.branchTypeManually")}`
      );
    } finally {
      setBranchesLoading(false);
    }
  };

  // Warn (without blocking) when the typed branch doesn't match any loaded
  // branch/tag — the most common cause of a failed clone. Only meaningful once
  // branches have actually loaded for the current URL.
  const trimmedBranch = branch.trim();
  const branchMatchesLoaded =
    trimmedBranch === "" ||
    branchOptions.some((o) => o.value === trimmedBranch);
  const showBranchMismatchWarning =
    !!loadedBranchesFor &&
    loadedBranchesFor === gitUrl.trim() &&
    !branchMatchesLoaded;

  // Git host allowlist (fail-closed): empty list means URL analysis is off.
  const gitAnalysisDisabled = allowedHosts !== null && allowedHosts.length === 0;
  const typedHost = extractGitHost(gitUrl);
  const hostNotAllowed =
    sourceType === "git" &&
    !!typedHost &&
    allowedHosts !== null &&
    allowedHosts.length > 0 &&
    !hostInAllowlist(typedHost, allowedHosts);

  const gitUrlHasCredentials =
    sourceType === "git" && gitUrlHasEmbeddedCredentials(gitUrl) && !allowCredsInUrl;
  // Each condition is one the server would reject. Branch loading is NOT a
  // validity condition: blocking on it lets a blur-triggered fetchBranches()
  // (fired when the button steals focus from the URL field) disable the button
  // mid-click, which swallows the user's first click. The server is
  // authoritative on whether the branch exists, so an in-flight lookup must not
  // gate submission.
  const isGitValid =
    gitUrl.trim().length > 0 &&
    !gitAnalysisDisabled &&
    !gitUrlHasCredentials &&
    !hostNotAllowed &&
    !branchesError &&
    !showBranchMismatchWarning;

  return {
    gitUrl,
    branch,
    setBranch,
    gitSpaceName,
    gitSpaceNameEdited,
    branchOptions,
    branchesLoading,
    branchesError,
    loadedBranchesFor,
    trimmedBranch,
    showBranchMismatchWarning,
    gitAnalysisDisabled,
    typedHost,
    hostNotAllowed,
    gitUrlHasCredentials,
    isGitValid,
    handleGitUrlChange,
    handleGitSpaceNameChange,
    fetchBranches,
  };
}

export interface GitSourceFormProps {
  form: GitSourceFormState;
  allowedHosts: string[] | null;
  connectionsEnabled: boolean;
  hasConnections: boolean | null;
}

export default function GitSourceForm({
  form,
  allowedHosts,
  connectionsEnabled,
  hasConnections,
}: GitSourceFormProps) {
  const navigate = useNavigate();
  const { t } = useTranslation();
  const {
    gitUrl,
    branch,
    setBranch,
    gitSpaceName,
    gitSpaceNameEdited,
    branchOptions,
    branchesLoading,
    branchesError,
    loadedBranchesFor,
    trimmedBranch,
    showBranchMismatchWarning,
    gitAnalysisDisabled,
    typedHost,
    hostNotAllowed,
    gitUrlHasCredentials,
    handleGitUrlChange,
    handleGitSpaceNameChange,
    fetchBranches,
  } = form;

  return (
    <SpaceBetween size="l">
      {gitAnalysisDisabled && (
        <Alert type="warning" header={t("createSpace.urlDisabledHeader")}>
          {t("createSpace.urlDisabledBody")}
        </Alert>
      )}

      {connectionsEnabled && hasConnections === false && (
        <Alert type="warning" header={t("createSpace.publicOnlyHeader")}>
          {t("createSpace.publicOnlyPrefix")}{" "}
          <Link onFollow={(e) => { e.preventDefault(); navigate("/git-creds"); }}>
            {t("createSpace.gitCredentialsLink")}
          </Link>{" "}
          {t("createSpace.publicOnlySuffix")}
        </Alert>
      )}

      <Alert type="info">
        <SpaceBetween size="xs">
          <span>{t("createSpace.analyzeLanguages")}</span>
          <SupportedLanguageBadges />
          <span>{t("createSpace.otherLanguagesSkipped")}</span>
        </SpaceBetween>
      </Alert>

      <FormField
        label={
          <LabelWithInfo
            label={t("createSpace.spaceNameLabel")}
            info={t("createSpace.gitSpaceNameInfo")}
          />
        }
        description={t("createSpace.gitSpaceNameDescription")}
        constraintText={
          gitSpaceNameEdited
            ? t("createSpace.gitSpaceNameEdited")
            : t("createSpace.gitSpaceNameAuto")
        }
      >
        <Input
          value={gitSpaceName}
          onChange={({ detail }) => handleGitSpaceNameChange(detail.value)}
          placeholder={t("createSpace.gitSpaceNamePlaceholder")}
        />
      </FormField>

      <FormField
        label={
          <LabelWithInfo
            label={t("createSpace.gitUrlLabel")}
            info={
              <>
                {t("createSpace.gitUrlInfoPrefix")}
                <Box variant="code" display="inline"> .git</Box>
                {t("createSpace.gitUrlInfoSuffix")}
              </>
            }
          />
        }
        description={t("createSpace.gitUrlDescription")}
        constraintText={
          allowedHosts && allowedHosts.length > 0
            ? t("createSpace.gitUrlConstraintHosts", { hosts: allowedHosts.join(", ") })
            : t("createSpace.gitUrlConstraintDefault")
        }
        errorText={
          gitUrlHasCredentials
            ? t("createSpace.gitUrlErrCredentials")
            : hostNotAllowed
              ? t("createSpace.gitUrlErrHost", { host: typedHost, hosts: allowedHosts!.join(", ") })
              : undefined
        }
      >
        <Input
          value={gitUrl}
          onChange={({ detail }) => handleGitUrlChange(detail.value)}
          onBlur={() => fetchBranches()}
          placeholder="https://github.com/org/repo.git"
          type="url"
        />
      </FormField>

      <FormField
        label={
          <LabelWithInfo
            label={t("createSpace.branchLabel")}
            optional
            info={t("createSpace.branchInfo")}
          />
        }
        description={t("createSpace.branchDescription")}
        constraintText={t("createSpace.branchConstraint")}
        errorText={
          branchesError ??
          (showBranchMismatchWarning
            ? t("createSpace.branchMismatch", { branch: trimmedBranch })
            : undefined)
        }
      >
        <Autosuggest
          value={branch}
          onChange={({ detail }) => setBranch(detail.value)}
          onFocus={() => fetchBranches()}
          options={branchOptions}
          statusType={branchesLoading ? "loading" : "finished"}
          loadingText={t("createSpace.branchesLoading")}
          empty={
            loadedBranchesFor
              ? t("createSpace.branchesNone")
              : t("createSpace.branchesEnterUrl")
          }
          enteredTextLabel={(v) => t("createSpace.branchUse", { value: v })}
          placeholder={t("createSpace.branchPlaceholder")}
          ariaLabel={t("createSpace.branchAriaLabel")}
        />
      </FormField>
    </SpaceBetween>
  );
}
