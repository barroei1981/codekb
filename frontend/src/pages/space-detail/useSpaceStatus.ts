import { useCallback, useEffect, useRef, useState, type Dispatch, type SetStateAction } from "react";
import { useNavigate } from "react-router-dom";
import { useTranslation } from "react-i18next";
import { api, ApiError, type AnalysisStatus, type SpaceDetail as SpaceDetailType } from "../../api/client";

export interface SpaceStatusState {
  space: SpaceDetailType | null;
  setSpace: Dispatch<SetStateAction<SpaceDetailType | null>>;
  status: AnalysisStatus | null;
  loading: boolean;
  accessError: ApiError | null;
  spaceUnavailable: boolean;
  statusUnavailable: boolean;
  loadStatus: () => Promise<AnalysisStatus | null | undefined>;
  loadSpace: () => Promise<void>;
}

export function useSpaceStatus(
  spaceId: string | undefined,
  showError: (message: string) => void,
): SpaceStatusState {
  const { t } = useTranslation();
  const navigate = useNavigate();
  const [space, setSpace] = useState<SpaceDetailType | null>(null);
  const [status, setStatus] = useState<AnalysisStatus | null>(null);
  const [loading, setLoading] = useState(true);
  // A sticky read denial (read_denied / expired): stop polling and show an access
  // state. authorization_unavailable is excluded — it's transient (503), so we keep
  // polling and let it recover instead of stranding the page.
  const [accessError, setAccessError] = useState<ApiError | null>(null);
  // A transient 503 while loading a READY space's detail. The status poller is
  // stopped (READY is terminal), so a dedicated effect retries getSpace until it
  // recovers, and we show a retryable banner meanwhile instead of a dead spinner.
  const [spaceUnavailable, setSpaceUnavailable] = useState(false);
  // A transient 503 on GET /status (now behind the git read gate). status stays
  // null, so the main poller — guarded on status — never starts; a dedicated
  // effect retries loadStatus and we show a retryable banner meanwhile.
  const [statusUnavailable, setStatusUnavailable] = useState(false);

  const isTerminal = (s: string) => ["READY", "FAILED", "REFRESH_FAILED", "NOT_FOUND"].includes(s);
  // A refresh keeps the last completed snapshot viewable; initial analysis has nothing yet.
  const hasReadableSnapshot = (s: string) =>
    s === "READY" || s === "REFRESHING" || s === "REFRESH_FAILED";

  // A real denial halts polling; a transient 503 does not (the poller retries it).
  const isStickyAuthz = (e: unknown): e is ApiError =>
    e instanceof ApiError && e.isAuthz && !e.isAuthorizationUnavailable;

  const loadStatus = useCallback(async () => {
    if (!spaceId) return;
    try { const s = await api.getStatus(spaceId); setStatus(s); setStatusUnavailable(false); return s; }
    catch (e) {
      if (isStickyAuthz(e)) setAccessError(e);
      // Transient 503: flag for the retry effect below (the main poller needs a status to run).
      else if (e instanceof ApiError && e.isAuthorizationUnavailable) setStatusUnavailable(true);
      return null;
    }
  }, [spaceId]);

  const loadSpace = useCallback(async () => {
    if (!spaceId) return;
    try { const p = await api.getSpace(spaceId); setSpace(p); setSpaceUnavailable(false); }
    catch (e: any) {
      if (isStickyAuthz(e)) { setAccessError(e); return; }
      // Transient 503: flag for the retry effect below (and show a retryable banner).
      if (e instanceof ApiError && e.isAuthorizationUnavailable) { setSpaceUnavailable(true); return; }
      showError(t("spaceDetail.errLoadSpace", { message: e.message }));
    }
  }, [spaceId, t]);

  useEffect(() => {
    if (!spaceId) return;
    // React Router reuses this component across /spaces/:spaceId navigations, so
    // clear any prior access denial — otherwise a readable space would keep
    // showing the stale "no access" state and polling would stay disabled.
    setAccessError(null);
    setSpaceUnavailable(false);
    setStatusUnavailable(false);
    setLoading(true);
    (async () => {
      const s = await loadStatus();
      if (s && hasReadableSnapshot(s.status)) await loadSpace();
      setLoading(false);
    })();
  }, [spaceId, loadStatus, loadSpace]);

  useEffect(() => {
    if (!status || isTerminal(status.status) || accessError) return;
    const interval = setInterval(async () => {
      const s = await loadStatus();
      if (s && hasReadableSnapshot(s.status)) await loadSpace();
    }, 5000);
    return () => clearInterval(interval);
  }, [status, loadStatus, loadSpace, accessError]);

  // The status poller stops at READY, so a detail fetch that hit a transient 503
  // would otherwise never retry. Poll getSpace here until it loads or recovers.
  useEffect(() => {
    if (!spaceUnavailable || space || accessError) return;
    const interval = setInterval(() => { loadSpace(); }, 5000);
    return () => clearInterval(interval);
  }, [spaceUnavailable, space, accessError, loadSpace]);

  // Retry loadStatus after a transient 503 until it recovers (see statusUnavailable).
  useEffect(() => {
    if (!statusUnavailable || status || accessError) return;
    const interval = setInterval(() => { loadStatus(); }, 5000);
    return () => clearInterval(interval);
  }, [statusUnavailable, status, accessError, loadStatus]);

  // Return to the space list once an in-progress deletion finishes (the
  // DELETING view promises this). The 5s poller above keeps running while the
  // space is DELETING and picks up the terminal NOT_FOUND the backend writes
  // when deletion completes. Guard on having actually observed DELETING so a
  // direct load of a missing space — where status resolves to NOT_FOUND — does
  // not bounce to "/".
  const sawDeletingRef = useRef(false);
  // Scope the DELETING→NOT_FOUND detection to the current space. React Router
  // reuses this component instance across /spaces/:spaceId params, so reset the
  // latch when spaceId changes — otherwise a space that was DELETING would make
  // a later, different space that resolves to NOT_FOUND bounce to "/".
  useEffect(() => {
    sawDeletingRef.current = false;
  }, [spaceId]);
  useEffect(() => {
    if (status?.status === "DELETING") {
      sawDeletingRef.current = true;
    } else if (sawDeletingRef.current && status?.status === "NOT_FOUND") {
      navigate("/");
    }
  }, [status, navigate]);

  return {
    space,
    setSpace,
    status,
    loading,
    accessError,
    spaceUnavailable,
    statusUnavailable,
    loadStatus,
    loadSpace,
  };
}
