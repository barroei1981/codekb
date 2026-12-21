import { useEffect, useMemo, useState } from "react";
import { useTranslation } from "react-i18next";
import { useQueryClient } from "@tanstack/react-query";
import type { FlashbarProps } from "@cloudscape-design/components/flashbar";
import { api, Hyperspace, isQueryable, SpaceSummary } from "../../api/client";

/** A member row shown in the tables — merges hyperspace membership with the
 *  richer per-space summary (languages, live status) from the spaces list. */
export interface MemberRow {
  space_id: string;
  space_name?: string;
  status: string;
  component_count?: number;
  languages?: string[];
}

export const MIN_SPACES = 1;

export interface MemberEditingState {
  memberIds: string[];
  memberRows: MemberRow[];
  availableSpaces: SpaceSummary[];
  memberSelection: MemberRow[];
  setMemberSelection: (selection: MemberRow[]) => void;
  memberFilter: string;
  setMemberFilter: (filter: string) => void;
  memberPage: number;
  setMemberPage: (page: number) => void;
  addSelection: SpaceSummary[];
  setAddSelection: (selection: SpaceSummary[]) => void;
  addFilter: string;
  setAddFilter: (filter: string) => void;
  addPage: number;
  setAddPage: (page: number) => void;
  pageSize: number;
  filteredMembers: MemberRow[];
  filteredAvailable: SpaceSummary[];
  memberPageItems: MemberRow[];
  addPageItems: SpaceSummary[];
  removeMembers: (ids: string[]) => void;
  addSpaces: (toAdd: SpaceSummary[]) => void;
  dirty: boolean;
  canSave: boolean;
  saving: boolean;
  handleSave: () => Promise<void>;
  handleReset: () => void;
}

/** Staged edit of the member set: seeded from the fetched hyperspace and sent
 *  to the API only on Save. */
export function useMemberEditing(
  hyperspaceId: string | undefined,
  hyperspace: Hyperspace | undefined,
  spaces: SpaceSummary[],
  setFlash: (messages: FlashbarProps.MessageDefinition[]) => void,
  showError: (message: string) => void,
): MemberEditingState {
  const { t } = useTranslation();
  const queryClient = useQueryClient();

  // Working (staged) edit state — initialized from the fetched hyperspace and
  // applied only when the user clicks Save. This avoids the stale-selection
  // pitfalls of the old modal: the page always seeds from its own fresh fetch.
  const [memberIds, setMemberIds] = useState<string[]>([]);
  const [baseline, setBaseline] = useState<{ ids: string[] }>({ ids: [] });

  const [saving, setSaving] = useState(false);

  // Table UI state
  const [memberSelection, setMemberSelection] = useState<MemberRow[]>([]);
  const [memberFilter, setMemberFilter] = useState("");
  const [memberPage, setMemberPage] = useState(1);
  const [addSelection, setAddSelection] = useState<SpaceSummary[]>([]);
  const [addFilter, setAddFilter] = useState("");
  const [addPage, setAddPage] = useState(1);
  const pageSize = 10;

  // Seed working state whenever a fresh hyperspace arrives.
  useEffect(() => {
    if (!hyperspace) return;
    setMemberIds(hyperspace.space_ids);
    setBaseline({ ids: hyperspace.space_ids });
    setMemberSelection([]);
    setAddSelection([]);
  }, [hyperspace]);

  // Lookup of space_id -> rich summary from the spaces list.
  const spaceById = useMemo(() => {
    const m = new Map<string, SpaceSummary>();
    for (const s of spaces) m.set(s.space_id, s);
    return m;
  }, [spaces]);

  // Member rows for the current working set. Prefer the live spaces summary;
  // fall back to the hyperspace's enriched membership; finally mark unknown
  // members as deleted/missing.
  const memberRows = useMemo<MemberRow[]>(() => {
    const enrichedById = new Map((hyperspace?.spaces ?? []).map((s) => [s.space_id, s]));
    return memberIds.map((sid) => {
      const live = spaceById.get(sid);
      const enriched = enrichedById.get(sid);
      return {
        space_id: sid,
        space_name: live?.space_name ?? enriched?.space_name,
        status: live?.status ?? enriched?.status ?? "MISSING",
        component_count: live?.component_count ?? enriched?.component_count,
        languages: live?.languages,
      };
    });
  }, [memberIds, spaceById, hyperspace]);

  // Queryable spaces not already in the working member set, for the Add panel.
  const availableSpaces = useMemo(
    () =>
      spaces.filter((s) => isQueryable(s.status) && !memberIds.includes(s.space_id)),
    [spaces, memberIds],
  );

  const filteredMembers = useMemo(() => {
    const q = memberFilter.trim().toLowerCase();
    if (!q) return memberRows;
    return memberRows.filter(
      (m) =>
        m.space_id.toLowerCase().includes(q) ||
        (m.space_name ?? "").toLowerCase().includes(q),
    );
  }, [memberRows, memberFilter]);

  const filteredAvailable = useMemo(() => {
    const q = addFilter.trim().toLowerCase();
    if (!q) return availableSpaces;
    return availableSpaces.filter(
      (s) =>
        s.space_id.toLowerCase().includes(q) ||
        (s.space_name ?? "").toLowerCase().includes(q),
    );
  }, [availableSpaces, addFilter]);

  const memberPageItems = filteredMembers.slice((memberPage - 1) * pageSize, memberPage * pageSize);
  const addPageItems = filteredAvailable.slice((addPage - 1) * pageSize, addPage * pageSize);

  const removeMembers = (ids: string[]) => {
    const drop = new Set(ids);
    setMemberIds((prev) => prev.filter((id) => !drop.has(id)));
    setMemberSelection([]);
  };

  const addSpaces = (toAdd: SpaceSummary[]) => {
    setMemberIds((prev) => {
      const existing = new Set(prev);
      return [...prev, ...toAdd.map((s) => s.space_id).filter((id) => !existing.has(id))];
    });
    setAddSelection([]);
  };

  const membersChanged =
    memberIds.length !== baseline.ids.length ||
    memberIds.some((id) => !baseline.ids.includes(id));
  const dirty = membersChanged;
  const canSave = dirty && memberIds.length >= MIN_SPACES;

  const handleSave = async () => {
    if (!hyperspaceId || !canSave) return;
    setSaving(true);
    setFlash([]);
    try {
      await api.updateHyperspace(hyperspaceId, {
        space_ids: memberIds,
      });
      setFlash([
        {
          type: "success",
          content: t("hyperspaceDetail.flashUpdated"),
          dismissible: true,
          onDismiss: () => setFlash([]),
        },
      ]);
      await queryClient.invalidateQueries({ queryKey: ["hyperspace", hyperspaceId] });
      queryClient.invalidateQueries({ queryKey: ["hyperspaces"] });
    } catch (e: any) {
      showError(e.message || t("hyperspaceDetail.updateFailed"));
    } finally {
      setSaving(false);
    }
  };

  const handleReset = () => {
    setMemberIds(baseline.ids);
    setMemberSelection([]);
    setAddSelection([]);
  };

  return {
    memberIds,
    memberRows,
    availableSpaces,
    memberSelection,
    setMemberSelection,
    memberFilter,
    setMemberFilter,
    memberPage,
    setMemberPage,
    addSelection,
    setAddSelection,
    addFilter,
    setAddFilter,
    addPage,
    setAddPage,
    pageSize,
    filteredMembers,
    filteredAvailable,
    memberPageItems,
    addPageItems,
    removeMembers,
    addSpaces,
    dirty,
    canSave,
    saving,
    handleSave,
    handleReset,
  };
}
