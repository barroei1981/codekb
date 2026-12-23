import { request } from "./http";

export interface AuditEntry {
  schema_version: number;
  entry_id: string;
  time: string;
  actor: { subject: string; auth_mode: string };
  action: string;
  object: { type: string; id: string };
  outcome: "allowed" | "denied" | "succeeded" | "failed";
  detail: Record<string, unknown> | null;
  request_id: string | null;
}

export interface AuditPage {
  entries: AuditEntry[];
  next_cursor: string | null;
}

export interface AuditFilters {
  space?: string;
  user?: string;
  action?: string;
  from?: string;
  to?: string;
}

export const auditApi = {
  listAudit: (params: AuditFilters & { cursor?: string }) => {
    const query = new URLSearchParams(Object.entries(params).filter(([, value]) => value) as [string, string][]);
    return request<AuditPage>(`/audit?${query}`);
  },
};
