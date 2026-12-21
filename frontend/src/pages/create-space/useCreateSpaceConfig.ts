import { useState, useEffect } from "react";
import { api } from "../../api/client";

export interface CreateSpaceConfig {
  infraReady: boolean | null;
  allowedHosts: string[] | null;
  zipUploadEnabled: boolean;
  // Whether the server accepts credentials embedded in a git URL.
  allowCredsInUrl: boolean;
  // Whether any git provider is configured — the connections feature is off otherwise.
  connectionsEnabled: boolean;
  // null = still loading; false = no git-provider connection saved yet.
  hasConnections: boolean | null;
  relevanceEnabled: boolean;
}

export function useCreateSpaceConfig(): CreateSpaceConfig {
  const [relevanceEnabled, setRelevanceEnabled] = useState(true);
  const [infraReady, setInfraReady] = useState<boolean | null>(null);
  const [allowedHosts, setAllowedHosts] = useState<string[] | null>(null);
  const [zipUploadEnabled, setZipUploadEnabled] = useState(true);
  const [allowCredsInUrl, setAllowCredsInUrl] = useState(false);
  const [connectionsEnabled, setConnectionsEnabled] = useState(false);
  const [hasConnections, setHasConnections] = useState<boolean | null>(null);

  useEffect(() => {
    api.getConfig()
      .then((c) => {
        setInfraReady(c.infrastructure.ready);
        setAllowedHosts(c.allowed_git_hosts);
        setZipUploadEnabled(c.zip_upload_enabled);
        setAllowCredsInUrl(c.allow_credentials_in_git_url ?? false);
        setConnectionsEnabled((c.git_credential_providers ?? []).length > 0);
        setRelevanceEnabled(c.business_relevance_enabled ?? true);
      })
      .catch(() => {
        setInfraReady(false);
        setAllowedHosts(null);
      });
    api.listGitCredentials()
      .then((list) => setHasConnections(list.length > 0))
      .catch(() => setHasConnections(null));
  }, []);

  return {
    infraReady,
    allowedHosts,
    zipUploadEnabled,
    allowCredsInUrl,
    connectionsEnabled,
    hasConnections,
    relevanceEnabled,
  };
}
