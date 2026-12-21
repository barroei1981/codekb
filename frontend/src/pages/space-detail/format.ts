import type { AnalysisStatus } from "../../api/client";

// Space Overview docs are generated with a top-level `# <Title>` heading that
// duplicates the section header rendered above the content (and the selector
// card). Strip a single leading level-1 heading so the title isn't repeated.
// Handles already-generated docs whose H1 is baked into the stored markdown.
export function stripLeadingTitleHeading(markdown: string): string {
  if (!markdown) return markdown;
  return markdown.replace(/^(?:[ \t]*\r?\n)*#[ \t]+[^\n]*\r?\n?/, "");
}

export function fmtWhen(iso?: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "—";
  // Render in UTC for consistency with the pipeline step rows and backend logs.
  return (
    d.toLocaleString([], {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      second: "2-digit",
      timeZone: "UTC",
    }) + " UTC"
  );
}

/** Minute-precision UTC timestamp for run headers, e.g. "Jul 3, 2026, 01:42 PM UTC". */
export function fmtWhenShort(iso?: string): string | undefined {
  if (!iso) return undefined;
  const d = new Date(iso);
  if (isNaN(d.getTime())) return undefined;
  return (
    d.toLocaleString([], {
      year: "numeric",
      month: "short",
      day: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      timeZone: "UTC",
    }) + " UTC"
  );
}

/** Formatted UTC start time of a pipeline run, derived from its earliest step.
 * ISO-8601 UTC strings sort chronologically, so the first is the start. */
export function fmtRunStart(
  steps: NonNullable<AnalysisStatus["pipeline_steps"]>,
): string | undefined {
  const earliest = steps
    .map((s) => s.started_at)
    .filter((t): t is string => !!t)
    .sort()[0];
  return fmtWhenShort(earliest);
}

export function formatTimestamp(iso: string): string {
  try {
    return new Date(iso).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit", second: "2-digit", timeZone: "UTC" }) + " UTC";
  } catch {
    return iso;
  }
}

export function formatDuration(startedAt?: string, endedAt?: string): string {
  if (!startedAt) return "—";
  const start = new Date(startedAt).getTime();
  const end = endedAt ? new Date(endedAt).getTime() : Date.now();
  const seconds = Math.round((end - start) / 1000);
  if (seconds < 60) return `${seconds}s`;
  const mins = Math.floor(seconds / 60);
  const secs = seconds % 60;
  return `${mins}m ${secs}s`;
}
