import { useEffect, useRef, useState } from "react";
import { useTranslation } from "react-i18next";
import { api } from "../../api/client";
import { useDefaultTopK } from "../../hooks/useSearchDefaults";

export const TYPE_OPTIONS = [
  { labelKey: "spaceDetail.typeAll", value: "" },
  { labelKey: "spaceDetail.typeFunctions", value: "function" },
  { labelKey: "spaceDetail.typeClasses", value: "class" },
  { labelKey: "spaceDetail.typeMethods", value: "method" },
  { labelKey: "spaceDetail.typeVariables", value: "variable" },
];

export type ComponentExplorerState = ReturnType<typeof useComponentExplorer>;

export function useComponentExplorer(spaceId: string | undefined, showError: (message: string) => void) {
  const { t } = useTranslation();
  // Explorer: component search
  const [searchPattern, setSearchPattern] = useState("");
  const [typeFilter, setTypeFilter] = useState(TYPE_OPTIONS[0]);
  const [components, setComponents] = useState<Record<string, any>[]>([]);
  const [searchedPattern, setSearchedPattern] = useState<string | null>(null);
  const [compLoading, setCompLoading] = useState(false);

  // Explorer: semantic search
  const defaultTopK = useDefaultTopK();
  const [semanticQuery, setSemanticQuery] = useState("");
  const [semanticTopK, setSemanticTopK] = useState<string>(String(defaultTopK));
  const semanticTopKTouched = useRef(false);
  const [semanticResults, setSemanticResults] = useState<Record<string, any>[]>([]);
  const [searchedSemanticQuery, setSearchedSemanticQuery] = useState<string | null>(null);
  const [semanticLoading, setSemanticLoading] = useState(false);

  // Seed the Top K input from config once it arrives, unless the user has
  // already edited it.
  useEffect(() => {
    if (!semanticTopKTouched.current) setSemanticTopK(String(defaultTopK));
  }, [defaultTopK]);

  // Explorer: detail panel (per-tab to avoid cross-tab bleed)
  const [syntacticDetail, setSyntacticDetail] = useState<Record<string, any> | null>(null);
  const [syntacticFlow, setSyntacticFlow] = useState<Record<string, any> | null>(null);
  const [syntacticDeps, setSyntacticDeps] = useState<Record<string, any> | null>(null);
  const [syntacticDetailLoading, setSyntacticDetailLoading] = useState(false);
  const [syntacticFlowLoading, setSyntacticFlowLoading] = useState(false);
  const [syntacticDepsLoading, setSyntacticDepsLoading] = useState(false);

  const [semanticDetail, setSemanticDetail] = useState<Record<string, any> | null>(null);
  const [semanticFlow, setSemanticFlow] = useState<Record<string, any> | null>(null);
  const [semanticDeps, setSemanticDeps] = useState<Record<string, any> | null>(null);
  const [semanticDetailLoading, setSemanticDetailLoading] = useState(false);
  const [semanticFlowLoading, setSemanticFlowLoading] = useState(false);
  const [semanticDepsLoading, setSemanticDepsLoading] = useState(false);

  const syntacticDetailRef = useRef<HTMLDivElement>(null);
  const semanticDetailRef = useRef<HTMLDivElement>(null);

  // Explorer handlers
  const handleComponentSearch = async () => {
    if (!spaceId) return;
    setCompLoading(true);
    setSyntacticDetail(null); setSyntacticFlow(null); setSyntacticDeps(null);
    try {
      const params: { pattern?: string; type?: string } = {};
      if (searchPattern.trim()) params.pattern = searchPattern.trim();
      if (typeFilter.value) params.type = typeFilter.value;
      setComponents(await api.listComponents(spaceId, params));
      setSearchedPattern(searchPattern.trim());
    } catch (e: any) { showError(t("spaceDetail.errComponentSearch", { message: e.message })); }
    finally { setCompLoading(false); }
  };

  const handleSemanticSearch = async () => {
    if (!spaceId || !semanticQuery.trim()) return;
    setSemanticLoading(true);
    setSemanticDetail(null); setSemanticFlow(null); setSemanticDeps(null);
    try {
      setSemanticResults(await api.semanticSearch(spaceId, semanticQuery.trim(), parseInt(semanticTopK) || defaultTopK));
      setSearchedSemanticQuery(semanticQuery.trim());
    }
    catch (e: any) { showError(t("spaceDetail.errSemanticSearch", { message: e.message })); }
    finally { setSemanticLoading(false); }
  };

  // Per-tab component selection handlers
  const handleSelectSyntactic = async (name: string) => {
    if (!spaceId) return;
    setSyntacticDetailLoading(true); setSyntacticFlow(null); setSyntacticDeps(null);
    try {
      setSyntacticDetail(await api.findComponent(spaceId, name));
      setTimeout(() => syntacticDetailRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 100);
    }
    catch (e: any) { showError(t("spaceDetail.errLoadComponent", { message: e.message })); }
    finally { setSyntacticDetailLoading(false); }
  };

  const handleSelectSemantic = async (name: string) => {
    if (!spaceId) return;
    setSemanticDetailLoading(true); setSemanticFlow(null); setSemanticDeps(null);
    try {
      setSemanticDetail(await api.findComponent(spaceId, name));
      setTimeout(() => semanticDetailRef.current?.scrollIntoView({ behavior: "smooth", block: "start" }), 100);
    }
    catch (e: any) { showError(t("spaceDetail.errLoadComponent", { message: e.message })); }
    finally { setSemanticDetailLoading(false); }
  };

  const handleTraceSyntacticFlow = async () => {
    if (!spaceId || !syntacticDetail) return;
    setSyntacticFlowLoading(true);
    try { setSyntacticFlow(await api.traceFlow(spaceId, syntacticDetail.name)); }
    catch (e: any) { showError(t("spaceDetail.errFlowTrace", { message: e.message })); }
    finally { setSyntacticFlowLoading(false); }
  };

  const handleTraceSemanticFlow = async () => {
    if (!spaceId || !semanticDetail) return;
    setSemanticFlowLoading(true);
    try { setSemanticFlow(await api.traceFlow(spaceId, semanticDetail.name)); }
    catch (e: any) { showError(t("spaceDetail.errFlowTrace", { message: e.message })); }
    finally { setSemanticFlowLoading(false); }
  };

  const handleShowSyntacticDeps = async () => {
    if (!spaceId || !syntacticDetail) return;
    setSyntacticDepsLoading(true);
    try { setSyntacticDeps(await api.showDependencies(spaceId, syntacticDetail.name)); }
    catch (e: any) { showError(t("spaceDetail.errDependencies", { message: e.message })); }
    finally { setSyntacticDepsLoading(false); }
  };

  const handleShowSemanticDeps = async () => {
    if (!spaceId || !semanticDetail) return;
    setSemanticDepsLoading(true);
    try { setSemanticDeps(await api.showDependencies(spaceId, semanticDetail.name)); }
    catch (e: any) { showError(t("spaceDetail.errDependencies", { message: e.message })); }
    finally { setSemanticDepsLoading(false); }
  };

  return {
    searchPattern,
    setSearchPattern,
    typeFilter,
    setTypeFilter,
    components,
    searchedPattern,
    compLoading,
    semanticQuery,
    setSemanticQuery,
    semanticTopK,
    setSemanticTopK,
    semanticTopKTouched,
    semanticResults,
    searchedSemanticQuery,
    semanticLoading,
    syntacticDetail,
    syntacticFlow,
    syntacticDeps,
    syntacticDetailLoading,
    syntacticFlowLoading,
    syntacticDepsLoading,
    semanticDetail,
    semanticFlow,
    semanticDeps,
    semanticDetailLoading,
    semanticFlowLoading,
    semanticDepsLoading,
    syntacticDetailRef,
    semanticDetailRef,
    handleComponentSearch,
    handleSemanticSearch,
    handleSelectSyntactic,
    handleSelectSemantic,
    handleTraceSyntacticFlow,
    handleTraceSemanticFlow,
    handleShowSyntacticDeps,
    handleShowSemanticDeps,
  };
}
