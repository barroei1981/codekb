export function stripLeadingTitleHeading(markdown: string): string {
  if (!markdown) return markdown;
  return markdown.replace(/^(?:[ \t]*\r?\n)*#[ \t]+[^\n]*\r?\n?/, "");
}

export function fmtWhenUtc(iso?: string): string {
  if (!iso) return "—";
  const d = new Date(iso);
  if (isNaN(d.getTime())) return "—";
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
