import type { EstimateResult } from "./api/estimates";

/** "1.25 USD", or null when the deployment configures no prices. */
export function formatCost(result: EstimateResult): string | null {
  if (result.estimated_cost === null) return null;
  const amount = result.estimated_cost.toLocaleString(undefined, { maximumFractionDigits: 2 });
  return `${amount} ${result.currency}`;
}
