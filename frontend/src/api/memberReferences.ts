/** What a mainframe member names (a program, a copybook) and what it was linked to. */
export interface MemberReference {
  kind: string;
  target_name: string;
  line: number;
  status: "resolved" | "unresolved" | "ambiguous";
  target_ids: string[];
  reason?: string | null;
  detail?: Record<string, unknown> | null;
}
