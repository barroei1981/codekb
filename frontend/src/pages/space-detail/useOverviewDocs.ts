import { useEffect, useState, type Dispatch, type SetStateAction } from "react";
import { useTranslation } from "react-i18next";
import { api, ApiError, type AnalysisStatus, type SpaceDetail as SpaceDetailType } from "../../api/client";
import { SUPPORTED_LANGUAGES, DEFAULT_LANGUAGE, isSupportedLanguage } from "../../i18n/languages";
import { stripLeadingTitleHeading } from "./format";

export interface OverviewDocsActions {
  setSpace: Dispatch<SetStateAction<SpaceDetailType | null>>;
  loadStatus: () => Promise<AnalysisStatus | null | undefined>;
  accessError: ApiError | null;
  isRefreshing: boolean;
  showError: (message: string) => void;
}

export type OverviewDocsState = ReturnType<typeof useOverviewDocs>;

export function useOverviewDocs(
  spaceId: string | undefined,
  status: AnalysisStatus | null,
  space: SpaceDetailType | null,
  { setSpace, loadStatus, accessError, isRefreshing, showError }: OverviewDocsActions,
) {
  const { t, i18n } = useTranslation();

  // Space Overview
  const [overviewDocs, setOverviewDocs] = useState<Record<string, string>>({});
  const [overviewLoading, setOverviewLoading] = useState<Record<string, boolean>>({});
  const [overviewLoadFailed, setOverviewLoadFailed] = useState<Record<string, boolean>>({});
  const [activeOverviewDoc, setActiveOverviewDoc] = useState<string | null>(null);
  const [overviewSubmitting, setOverviewSubmitting] = useState(false);
  // The Overview generate/regenerate buttons open a language menu; picking a
  // language starts generation in it (the request also saves it on the space).
  // Items read "Generate in <language>", with the language named in the UI
  // language. The regenerate menus check the existing overview's language
  // (unset/unsupported means it was generated in en); the generate menu checks
  // nothing because no overview exists yet.
  const storedOverviewLanguage = space?.overview_language;
  const currentOverviewLanguage: string = isSupportedLanguage(storedOverviewLanguage)
    ? storedOverviewLanguage
    : DEFAULT_LANGUAGE;
  const languageNames = new Intl.DisplayNames([i18n.resolvedLanguage ?? DEFAULT_LANGUAGE], { type: "language" });
  const languageName = (l: (typeof SUPPORTED_LANGUAGES)[number]) => languageNames.of(l.languageCode) ?? l.displayName;
  const generateLanguageItems = SUPPORTED_LANGUAGES.map((l) => ({
    id: l.languageCode as string,
    text: t("spaceDetail.generateInLanguage", { language: languageName(l) }),
  }));
  const overviewLanguageItems = SUPPORTED_LANGUAGES.map((l) => ({
    id: l.languageCode as string,
    text: t("spaceDetail.regenerateInLanguage", { language: languageName(l) }),
    itemType: "checkbox" as const,
    checked: l.languageCode === currentOverviewLanguage,
  }));

  // A manual call always attempts a fetch (retries a previously failed doc).
  // The auto-retry loop is prevented in the eager-load effect, which skips
  // keys in overviewLoadFailed — not here.
  const loadOverviewDoc = async (docKey: string) => {
    if (!spaceId || overviewDocs[docKey] || overviewLoading[docKey]) return;
    setOverviewLoading((prev) => ({ ...prev, [docKey]: true }));
    try {
      const content = await api.getOverviewDocument(spaceId, docKey);
      setOverviewDocs((prev) => ({ ...prev, [docKey]: content }));
      setOverviewLoadFailed((prev) => {
        if (!prev[docKey]) return prev;
        const { [docKey]: _removed, ...rest } = prev;
        return rest;
      });
    } catch (e: any) {
      setOverviewLoadFailed((prev) => ({ ...prev, [docKey]: true }));
      showError(t("spaceDetail.errLoadOverviewDoc", { message: e.message }));
    } finally {
      setOverviewLoading((prev) => ({ ...prev, [docKey]: false }));
    }
  };

  const overviewDocDefs = status?.space_overview_docs ?? [];
  const overviewGenerating = overviewSubmitting || status?.overview_status === "in_progress";
  const allOverviewDocsLoaded =
    overviewDocDefs.length > 0 && overviewDocDefs.every((d) => overviewDocs[d.key]);
  // One combined Markdown document: title + each section under its own heading.
  // Docs carry no top-level H1 (stripped defensively), so headings don't double up.
  const combinedOverviewMd = allOverviewDocsLoaded
    ? [
        `# ${t("spaceDetail.combinedTitle", { name: space?.space_name || spaceId })}`,
        "",
        ...overviewDocDefs.flatMap((d) => [
          `## ${d.title}`,
          "",
          stripLeadingTitleHeading(overviewDocs[d.key]).trim(),
          "",
        ]),
      ].join("\n")
    : "";

  // Generate (or regenerate from scratch) the Space Overview. Clears any
  // locally-cached doc content so freshly generated docs are re-fetched.
  const generateOverview = async (language: string) => {
    if (!spaceId || overviewGenerating || isRefreshing) return;
    setOverviewSubmitting(true);
    try {
      await api.generateOverview(spaceId, language);
      setSpace((prev) => (prev ? { ...prev, overview_language: language } : prev));
      setOverviewDocs({});
      setOverviewLoadFailed({});
      setActiveOverviewDoc(null);
      await loadStatus();
    } catch (e: any) {
      showError(t("spaceDetail.errStartOverview", { message: e.message }));
    } finally {
      setOverviewSubmitting(false);
    }
  };

  // Auto-select first overview doc when docs are available and none is selected.
  // Skip entirely while (re)generating: the catalog may briefly still reference
  // documents that have just been deleted server-side, and fetching them would
  // 404. Once generation completes and the catalog repopulates, this re-runs.
  useEffect(() => {
    if (overviewGenerating) return;
    if (overviewDocDefs.length > 0 && !activeOverviewDoc) {
      setActiveOverviewDoc(overviewDocDefs[0].key);
    }
  }, [overviewGenerating, overviewDocDefs, activeOverviewDoc]);

  // Eager-load every overview doc so switching cards is instant and "Copy as
  // Markdown" can assemble the full document without a fetch.
  useEffect(() => {
    if (overviewGenerating) return;
    for (const doc of overviewDocDefs) {
      if (!overviewDocs[doc.key] && !overviewLoading[doc.key] && !overviewLoadFailed[doc.key]) {
        loadOverviewDoc(doc.key);
      }
    }
  }, [overviewGenerating, overviewDocDefs, overviewDocs, overviewLoading, overviewLoadFailed]);

  // Poll status while overview is generating
  useEffect(() => {
    if (!overviewGenerating || accessError) return;
    const interval = setInterval(async () => {
      await loadStatus();
    }, 5000);
    return () => clearInterval(interval);
  }, [overviewGenerating, loadStatus, accessError]);

  return {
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
  };
}
