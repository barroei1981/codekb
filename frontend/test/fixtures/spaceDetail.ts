import {
  ApiError,
  type AnalysisStatus,
  type AppConfig,
  type SpaceDetail,
} from '../../src/api/client';

export const SPACE_ID = 'sp-1';

const CREATED_AT = '2026-03-01T10:15:00Z';
const COMMIT_HASH = '0123456789abcdef0123456789abcdef01234567';

export const SYSTEM_PATTERNS = ['node_modules/**', '*.min.js'];

export const appConfig: AppConfig = {
  default_top_k: 7,
  exclude_patterns: SYSTEM_PATTERNS,
  overview_generation_enabled: true,
} as AppConfig;

export const spaceDetail: SpaceDetail = {
  space_id: SPACE_ID,
  space_name: 'Payments Service',
  source_directory: '/workspace/payments',
  component_count: 1234,
  created_at: CREATED_AT,
  created_by: 'alice@example.com',
  version: '1.4.0',
  statistics: {
    total_lines: 56789,
    files_analyzed: 321,
    components_by_type: { function: 800, class: 200, method: 234 },
    components_by_language: { python: 900, typescript: 334 },
    skipped_files: { swift: 3, kotlin: 5 },
    skipped_file_count: 8,
  },
  vector_count: 1100,
  git_url: 'https://github.com/example/payments.git',
  git_commit_hash: COMMIT_HASH,
  overview_language: 'en',
  exclude_patterns: SYSTEM_PATTERNS,
  visibility: 'private',
};

const CLONE_STEP = { step: 'clone', status: 'completed', started_at: '2026-03-01T10:00:00Z', updated_at: '2026-03-01T10:00:20Z' };
const EXTRACT_STEP = { step: 'extract', status: 'completed', started_at: '2026-03-01T10:00:20Z', updated_at: '2026-03-01T10:01:20Z' };
const ANALYZE_STEP = { step: 'analyze', status: 'in_progress', started_at: '2026-03-01T10:01:20Z' };

const TOKEN_USAGE = {
  space_creation: {
    generated_at: '2026-03-01T10:15:00Z',
    totals: { input: 1000, output: 500, total: 1500, thinking: 100 },
    workloads: [
      { workload: 'summarization', model_id: 'model-a', thinking: 'enabled', effort: 'high', region: 'us-east-1', input: 800, output: 400, total: 1200, thinking_tokens: 100 },
      { workload: 'business_context', model_id: 'model-a', thinking: null, effort: null, region: 'us-east-1', input: 200, output: 100, total: 300 },
    ],
  },
  space_overview: {
    generation_count: 3,
    cumulative: { totals: { input: 3000, output: 900, total: 3900 } },
    recent: [
      { at: '2026-03-02T09:00:00Z', trigger: 'manual', totals: { input: 1000, output: 300, total: 1300 }, by_model: { 'model-a': { input: 1000, output: 300 } } },
    ],
  },
};

const BUSINESS_CONTEXT = {
  business_terms: ['invoice', 'refund'],
  technical_terms: ['ledger'],
  business_modules: ['billing'],
  entrypoint_patterns: [],
  confidence: 0.85,
  source: 'llm',
};

export const overviewDocs = [
  { key: 'business_overview', title: 'Business Overview', s3_path: 'a' },
  { key: 'application_architecture', title: 'Application Architecture', s3_path: 'b' },
  { key: 'technology_stack', title: 'Technology Stack', s3_path: 'c' },
];

export const overviewMarkdown: Record<string, string> = {
  business_overview: '# Business Overview\n\nPayments for **merchants**.',
  application_architecture: '# Architecture\n\nLayered services.',
  technology_stack: '# Stack\n\nPython and TypeScript.',
};

const REFRESH_RUN = {
  started_at: '2026-03-03T08:00:00Z',
  steps: [
    { step: 'clone', status: 'completed', started_at: '2026-03-03T08:00:00Z', updated_at: '2026-03-03T08:00:10Z' },
    { step: 'refresh_diff', status: 'in_progress', started_at: '2026-03-03T08:00:10Z' },
  ],
};

const readyBase: AnalysisStatus = {
  space_id: SPACE_ID,
  space_name: 'Payments Service',
  status: 'READY',
  git_url: 'https://github.com/example/payments.git',
  branch: 'main',
  git_commit_hash: COMMIT_HASH,
  pipeline_steps: [CLONE_STEP, EXTRACT_STEP],
  space_overview_docs: [],
  token_usage: TOKEN_USAGE,
  pricing_url: 'https://aws.amazon.com/bedrock/pricing/',
  bedrock_model: { model_id: 'model-a', region: 'us-east-1' },
};

export const readyStatus = readyBase;

export const readyWithRelevanceStatus: AnalysisStatus = {
  ...readyBase,
  omit_low_business_relevance: true,
  business_context: BUSINESS_CONTEXT,
  statistics: { business_relevance_tiers: { high: 5, medium: 4, heuristic: 3, low: 2 } },
};

export const readyWithOverviewStatus: AnalysisStatus = {
  ...readyBase,
  space_overview_docs: overviewDocs,
  overview_status: 'completed',
};

export const readyWithRefreshHistoryStatus: AnalysisStatus = {
  ...readyBase,
  refresh_pipeline_runs: [REFRESH_RUN],
  refresh_result: {
    files_added: 1, files_modified: 2, files_removed: 3, files_unchanged: 4,
    components_added: 5, components_removed: 6, components_reprocessed: 7,
    vectors_upserted: 8, vectors_deleted: 9, duration_s: 75,
  },
  space_overview_docs: overviewDocs.map((doc) => ({ ...doc, stale: true })),
  refresh_warning: 'Refresh finished with a warning',
  refresh_errors: ['component-a', 'component-b'],
};

export const analyzingStatus: AnalysisStatus = {
  space_id: SPACE_ID,
  space_name: 'Payments Service',
  status: 'ANALYZING',
  git_url: 'https://github.com/example/payments.git',
  branch: 'main',
  git_commit_hash: COMMIT_HASH,
  created_by: 'alice@example.com',
  started_at: '2026-03-01T10:00:00Z',
  current_step: 'summarize',
  summarize_total: 40,
  summarize_done: 10,
  summarize_percent: 25,
  pipeline_steps: [CLONE_STEP, EXTRACT_STEP, ANALYZE_STEP],
  statistics: { total_lines: 1200, files_analyzed: 12, components_by_language: { python: 5 } },
  business_context: BUSINESS_CONTEXT,
};

export const refreshingStatus: AnalysisStatus = {
  ...readyBase,
  status: 'REFRESHING',
  current_step: 'summarize_changed',
  summarize_total: 8,
  summarize_done: 2,
  summarize_percent: 25,
  refresh_pipeline_runs: [REFRESH_RUN],
};

export const refreshFailedStatus: AnalysisStatus = {
  ...readyBase,
  status: 'REFRESH_FAILED',
  error: 'Refresh crashed:\nbad merge',
  refresh_pipeline_runs: [
    { started_at: REFRESH_RUN.started_at, steps: [{ ...REFRESH_RUN.steps[0] }, { step: 'refresh_diff', status: 'failed', started_at: '2026-03-03T08:00:10Z', updated_at: '2026-03-03T08:00:12Z' }] },
  ],
  refresh_errors: ['component-a'],
};

export const failedStatus: AnalysisStatus = {
  space_id: SPACE_ID,
  space_name: 'Payments Service',
  status: 'FAILED',
  error: 'Clone failed: repository not found',
};

export const failedWithoutMessageStatus: AnalysisStatus = { ...failedStatus, error: undefined };

export const deletingStatus: AnalysisStatus = {
  space_id: SPACE_ID,
  space_name: 'Payments Service',
  status: 'DELETING',
};

export const notFoundStatus: AnalysisStatus = { space_id: SPACE_ID, status: 'NOT_FOUND' };

export const readDeniedError = new ApiError(403, { error: 'read_denied', message: 'You cannot read this space.' });
export const credentialsExpiredError = new ApiError(401, { error: 'git_credentials_expired', message: 'Your git token expired.' });
export const authorizationUnavailableError = new ApiError(503, { error: 'authorization_unavailable', message: 'Provider down.' });

export const componentList = [
  { id: 'c1', name: 'pay.charge', display_name: 'charge', type: 'function', language: 'python', file_path: 'pay/charge.py', line_number: 10, end_line_number: 40, business_behavior: { business_relevance_score: 8.25, business_relevance_tier: 'high', business_relevance_reasons: ['moves money', 'audited', 'third reason'] } },
  { id: 'c2', name: 'pay.Ledger', type: 'class', language: 'python', file_path: 'pay/ledger.py', line_number: 1, end_line_number: 90 },
];

export const functionComponent = {
  ...componentList[0],
  source_code: 'def charge(amount):\n    return amount',
  attributes: { documentation: 'Charges a card.' },
  business_behavior: { ...componentList[0].business_behavior, description: 'Charges the customer.' },
};

export const classComponent = { ...componentList[1], source_code: undefined };

export const flowResult = {
  flow_steps: [
    { caller: 'pay.charge', component: 'pay.Ledger', depth: 0 },
    { caller: 'pay.Ledger', component: 'pay.write', depth: 1 },
  ],
  display_names: { 'pay.charge': 'charge', 'pay.Ledger': 'Ledger' },
};

export const dependenciesResult = {
  direct_dependencies: ['pay.Ledger', 'pay.Ledger', 'pay.util'],
  dependents: ['pay.api'],
  coupling_strength: 'medium',
  display_names: { 'pay.Ledger': 'Ledger' },
};

export const semanticResults = [
  { key: 'pay.charge', display_name: 'charge', metadata: { type: 'function', space_id: SPACE_ID, description: 'Charges a card', business_relevance_score: 3, business_relevance_tier: 'low' } },
];
