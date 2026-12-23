import { useEffect, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQueryClient } from "@tanstack/react-query";
import { api, ApiError, Hyperspace, SpaceOverviewDoc } from "../../api/client";
import { stripLeadingTitleHeading } from "./format";

export interface HyperspaceOverviewState {
  overviewDocDefs: SpaceOverviewDoc[];
  overviewDocs: Record<string, string>;
  overviewLoading: Record<string, boolean>;
  activeOverviewDoc: string | null;
  setActiveOverviewDoc: (docKey: string | null) => void;
  overviewSubmitting: boolean;
  overviewConfirmVisible: boolean;
  setOverviewConfirmVisible: (visible: boolean) => void;
  overviewEnabled: boolean;
  overviewGenerating: boolean;
  overviewFailed: boolean;
  staleReasons: NonNullable<Hyperspace["overview_staleness"]>["reasons"];
  isStale: boolean;
  allOverviewDocsLoaded: boolean;
  combinedOverviewMd: string;
  loadOverviewDoc: (docKey: string) => Promise<void>;
  generateOverview: () => Promise<void>;
}

/** Hyperspace Overview (system-level, synthesized from member Space Overviews):
 *  document loading, generation, staleness and the combined Markdown copy. */
export function useHyperspaceOverview(
  hyperspaceId: string | undefined,
  hyperspace: Hyperspace | undefined,
  showError: (message: string) => void,
): HyperspaceOverviewState {
  const { t } = useTranslation();
  const queryClient = useQueryClient();

  const [overviewDocs, setOverviewDocs] = useState<Record<string, string>>({});
  const [overviewLoading, setOverviewLoading] = useState<Record<string, boolean>>({});
  const [overviewLoadFailed, setOverviewLoadFailed] = useState<Record<string, boolean>>({});
  const [activeOverviewDoc, setActiveOverviewDoc] = useState<string | null>(null);
  const [overviewSubmitting, setOverviewSubmitting] = useState(false);
  const [overviewConfirmVisible, setOverviewConfirmVisible] = useState(false);
  const [overviewEnabled, setOverviewEnabled] = useState(true);

  useEffect(() => {
    api
      .getConfig()
      .then((c) => setOverviewEnabled(c.overview_generation_enabled))
      .catch(() => {});
  }, []);

  const overviewDocDefs = hyperspace?.hyperspace_overview_docs ?? [];
  const overviewGenerating = overviewSubmitting || hyperspace?.overview_status === "in_progress";
  const overviewFailed = hyperspace?.overview_status === "failed";
  const staleReasons = hyperspace?.overview_staleness?.reasons ?? [];
  const isStale = !!hyperspace?.overview_staleness?.stale;
  const allOverviewDocsLoaded =
    overviewDocDefs.length > 0 && overviewDocDefs.every((d) => overviewDocs[d.key]);
  // One combined Markdown document: title + each section under its own heading.
  // The docs carry no top-level H1 (stripped defensively), so headings don't double up.
  const combinedOverviewMd = allOverviewDocsLoaded
    ? [
        `# ${t("hyperspaceDetail.overviewTitle", { name: hyperspace?.name ?? hyperspaceId })}`,
        "",
        ...overviewDocDefs.flatMap((d) => [
          `## ${d.title}`,
          "",
          stripLeadingTitleHeading(overviewDocs[d.key]).trim(),
          "",
        ]),
      ].join("\n")
    : "";

  // A manual call always attempts a fetch (retries a previously failed doc).
  // The auto-retry loop is prevented in the eager-load effect, which skips
  // keys in overviewLoadFailed — not here — so this stays free of stale-closure
  // issues around the failed flag.
  const loadOverviewDoc = async (docKey: string) => {
    if (!hyperspaceId || overviewDocs[docKey] || overviewLoading[docKey]) return;
    setOverviewLoading((prev) => ({ ...prev, [docKey]: true }));
    try {
      const content = await api.getHyperspaceOverviewDocument(hyperspaceId, docKey);
      setOverviewDocs((prev) => ({ ...prev, [docKey]: content }));
      // Clear any prior failure now that it loaded.
      setOverviewLoadFailed((prev) => {
        if (!prev[docKey]) return prev;
        const { [docKey]: _removed, ...rest } = prev;
        return rest;
      });
    } catch (e: any) {
      setOverviewLoadFailed((prev) => ({ ...prev, [docKey]: true }));
      // An authorization denial (e.g. a member you can't read) shows its own
      // message, naming the inaccessible spaces; other failures get the prefix.
      if (e instanceof ApiError && e.isAuthz) {
        showError(e.displayMessage);
      } else {
        showError(t("hyperspaceDetail.loadDocFailed", { message: e.message }));
      }
    } finally {
      setOverviewLoading((prev) => ({ ...prev, [docKey]: false }));
    }
  };

  // Generate (or regenerate from scratch) the hyperspace overview. Clears any
  // locally-cached doc content so freshly generated docs are re-fetched.
  const generateOverview = async () => {
    if (!hyperspaceId || overviewGenerating) return;
    setOverviewConfirmVisible(false);
    setOverviewSubmitting(true);
    try {
      await api.generateHyperspaceOverview(hyperspaceId);
      setOverviewDocs({});
      setOverviewLoadFailed({});
      setActiveOverviewDoc(null);
      await queryClient.invalidateQueries({ queryKey: ["hyperspace", hyperspaceId] });
    } catch (e: any) {
      showError(t("hyperspaceDetail.startFailed", { message: e.message }));
    } finally {
      setOverviewSubmitting(false);
    }
  };

  // Auto-select the first overview doc once docs are available. Skipped while
  // (re)generating: the catalog may briefly still reference just-deleted docs.
  useEffect(() => {
    if (overviewGenerating) return;
    if (overviewDocDefs.length > 0 && !activeOverviewDoc) {
      setActiveOverviewDoc(overviewDocDefs[0].key);
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [overviewGenerating, overviewDocDefs, activeOverviewDoc]);

  // Eager-load every overview doc (2 small files) so switching cards is instant
  // and "Copy as Markdown" can assemble the full document without a fetch.
  useEffect(() => {
    if (overviewGenerating) return;
    for (const doc of overviewDocDefs) {
      if (!overviewDocs[doc.key] && !overviewLoading[doc.key] && !overviewLoadFailed[doc.key]) {
        loadOverviewDoc(doc.key);
      }
    }
    // eslint-disable-next-line react-hooks/exhaustive-deps
  }, [overviewGenerating, overviewDocDefs, overviewDocs, overviewLoading, overviewLoadFailed]);

  // Poll the hyperspace while overview generation is in progress.
  useEffect(() => {
    if (!overviewGenerating) return;
    const interval = setInterval(() => {
      queryClient.invalidateQueries({ queryKey: ["hyperspace", hyperspaceId] });
    }, 5000);
    return () => clearInterval(interval);
  }, [overviewGenerating, hyperspaceId, queryClient]);

  return {
    overviewDocDefs,
    overviewDocs,
    overviewLoading,
    activeOverviewDoc,
    setActiveOverviewDoc,
    overviewSubmitting,
    overviewConfirmVisible,
    setOverviewConfirmVisible,
    overviewEnabled,
    overviewGenerating,
    overviewFailed,
    staleReasons,
    isStale,
    allOverviewDocsLoaded,
    combinedOverviewMd,
    loadOverviewDoc,
    generateOverview,
  };
}
