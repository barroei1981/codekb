import type { Hyperspace, SpaceSummary } from '../../src/api/client';

export const HYPERSPACE_ID = 'hs-1';

export const spaces: SpaceSummary[] = [
  {
    space_id: 'sp-alpha',
    space_name: 'Alpha service',
    status: 'READY',
    component_count: 12,
    languages: ['python', 'typescript'],
  },
  {
    space_id: 'sp-beta',
    space_name: 'Beta service',
    status: 'READY',
    component_count: 7,
    languages: ['go'],
  },
  {
    space_id: 'sp-gamma',
    space_name: 'Gamma service',
    status: 'REFRESH_FAILED',
    component_count: 3,
    languages: [],
  },
  { space_id: 'sp-delta', space_name: 'Delta service', status: 'ANALYZING' },
];

export const manySpaces: SpaceSummary[] = Array.from({ length: 12 }, (_, index) => ({
  space_id: `sp-bulk-${String(index).padStart(2, '0')}`,
  space_name: `Bulk space ${String(index).padStart(2, '0')}`,
  status: 'READY',
  component_count: index,
  languages: ['java'],
}));

export const readyHyperspace: Hyperspace = {
  hyperspace_id: HYPERSPACE_ID,
  name: 'Platform',
  space_ids: ['sp-alpha', 'sp-beta'],
  created_by: 'dev@example.com',
  updated_at: '2026-03-05T10:20:30Z',
  spaces: [
    { space_id: 'sp-alpha', status: 'READY', space_name: 'Alpha service', component_count: 12 },
    { space_id: 'sp-beta', status: 'READY', space_name: 'Beta service', component_count: 7 },
  ],
};

export const overviewDocDefinitions = [
  { key: 'system_overview', title: 'System overview', s3_path: 'hs/system_overview.md' },
  {
    key: 'space_interconnections',
    title: 'Space interconnections',
    s3_path: 'hs/space_interconnections.md',
  },
];

export const overviewDocContents: Record<string, string> = {
  system_overview: '# Platform overview\n\nThe system has **two** services.\n\n```mermaid\ngraph TD\n  A-->B\n```\n',
  space_interconnections: '\n# Links\n\n- alpha calls beta\n',
};

export const overviewInProgressHyperspace: Hyperspace = {
  ...readyHyperspace,
  overview_status: 'in_progress',
  overview_done: 1,
  overview_total: 3,
  overview_percent: 33,
};

export const overviewEnsuringHyperspace: Hyperspace = {
  ...readyHyperspace,
  overview_status: 'in_progress',
  overview_done: 0,
  overview_total: 0,
  overview_percent: 0,
};

export const overviewFailedHyperspace: Hyperspace = {
  ...readyHyperspace,
  overview_status: 'failed',
  overview_error: 'Bedrock throttled the request',
};

export const overviewFailedWithoutMessageHyperspace: Hyperspace = {
  ...readyHyperspace,
  overview_status: 'failed',
};

export const overviewReadyHyperspace: Hyperspace = {
  ...readyHyperspace,
  overview_status: 'completed',
  hyperspace_overview_docs: overviewDocDefinitions,
};

export const overviewStaleHyperspace: Hyperspace = {
  ...overviewReadyHyperspace,
  overview_staleness: {
    stale: true,
    reasons: [
      {
        space_id: 'sp-alpha',
        space_name: 'Alpha service',
        reason: 'code_changed',
        from_commit: '0123456789abcdef',
        to_commit: 'fedcba9876543210',
      },
      { space_id: 'sp-beta', space_name: 'Beta service', reason: 'code_changed' },
      { space_id: 'sp-gamma', reason: 'member_added' },
      { space_id: 'sp-old', space_name: 'Old service', reason: 'member_removed' },
      { space_id: 'sp-gone', reason: 'space_missing' },
      { space_id: 'sp-delta', space_name: 'Delta service', reason: 'not_ready' },
    ],
  },
};

export const overviewCurrentHyperspace: Hyperspace = {
  ...overviewReadyHyperspace,
  overview_staleness: { stale: false, reasons: [] },
};

export const tokenUsageHyperspace: Hyperspace = {
  ...overviewReadyHyperspace,
  pricing_url: 'https://example.com/bedrock-pricing',
  bedrock_model: { model_id: 'model-x', region: 'eu-west-1' },
  token_usage: {
    hyperspace_overview: {
      recent: [
        {
          at: '2026-03-01T08:00:00Z',
          trigger: 'regenerate',
          totals: { input: 1000, output: 250, total: 1250 },
          by_model: { 'model-x': { input: 1000, output: 250 } },
        },
        {
          at: '2026-03-02T09:30:00Z',
          totals: { input: 2000, output: 500, total: 2500, thinking: 100 },
          by_model: { 'model-x': { input: 2000, output: 500, thinking: 100 } },
        },
      ],
    },
  },
};

export const invalidHyperspace: Hyperspace = {
  ...readyHyperspace,
  invalid: true,
  space_ids: ['sp-alpha', 'sp-missing'],
  missing_space_ids: ['sp-missing'],
  spaces: [
    { space_id: 'sp-alpha', status: 'READY', space_name: 'Alpha service', component_count: 12 },
    { space_id: 'sp-missing', status: 'MISSING' },
  ],
};

export const partiallyInaccessibleHyperspace: Hyperspace = {
  ...readyHyperspace,
  inaccessible_space_ids: ['sp-beta'],
};

export const singleMemberHyperspace: Hyperspace = {
  ...readyHyperspace,
  space_ids: ['sp-alpha'],
  spaces: [{ space_id: 'sp-alpha', status: 'READY', space_name: 'Alpha service', component_count: 12 }],
};
