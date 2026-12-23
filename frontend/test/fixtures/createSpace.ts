import type { AppConfig, GitCredential, SpaceSummary } from '../../src/api/client';

export function buildConfig(overrides: Partial<AppConfig> = {}): AppConfig {
  return {
    default_top_k: 10,
    allowed_git_hosts: ['github.com', 'gitlab.example.com'],
    infrastructure: {
      ready: true,
      s3_bucket: { exists: true },
      vectors_bucket: { exists: true },
      vector_index: { exists: true },
      kms_key: { exists: true },
    },
    zip_upload_enabled: true,
    overview_generation_enabled: true,
    business_relevance_enabled: true,
    git_credential_providers: ['github'],
    allow_credentials_in_git_url: false,
    exclude_patterns: [],
    ...overrides,
  };
}

export const connectedCredentials: GitCredential[] = [
  { provider: 'github', username: 'octocat', status: 'connected' },
];

export const existingSpaces: SpaceSummary[] = [
  {
    space_id: 'old-fixture',
    status: 'FAILED',
    git_url: 'git@github.com:acme/fixture.git',
    source_type: 'git',
    created_by: 'alice',
    created_at: '2026-01-10T12:00:00Z',
  },
  {
    space_id: 'ready-fixture',
    status: 'READY',
    git_url: 'https://github.com/Acme/Fixture/',
    source_type: 'git',
    created_by: 'bob',
    created_at: '2026-02-10T12:00:00Z',
  },
  {
    space_id: 'refreshing-fixture',
    status: 'REFRESHING',
    git_url: 'https://token@github.com/acme/fixture.git',
    source_type: 'git',
    created_at: '2026-03-10T12:00:00Z',
  },
  {
    space_id: 'refresh-failed-fixture',
    status: 'REFRESH_FAILED',
    git_url: 'https://github.com/acme/fixture',
    source_type: 'git',
    created_at: '2026-04-10T12:00:00Z',
  },
  {
    space_id: 'odd-status-fixture',
    status: 'PENDING',
    git_url: 'https://github.com/acme/fixture',
    source_type: 'git',
    created_at: 'not-a-date',
  },
  {
    space_id: 'deleted-fixture',
    status: 'NOT_FOUND',
    git_url: 'https://github.com/acme/fixture',
    source_type: 'git',
  },
  {
    space_id: 'upload-fixture',
    status: 'READY',
    git_url: 'https://github.com/acme/fixture',
    source_type: 'upload',
  },
  {
    space_id: 'unrelated',
    status: 'READY',
    git_url: 'https://github.com/acme/other',
    source_type: 'git',
  },
];

export const branchList = {
  git_url: 'https://github.com/acme/widgets.git',
  branches: ['main', 'develop'],
  tags: ['v1.0.0'],
};

export const estimateResult = {
  files: 12,
  estimated_input_tokens: 34000,
  estimated_output_tokens: 5600,
  estimated_cost: 1.25,
  currency: 'USD',
  estimated_seconds: 90,
  assumptions: ['One description per function.'],
  model_id: 'model-a',
};

export const succeededEstimate = {
  estimate_id: 'estimate-1',
  state: 'succeeded' as const,
  result: estimateResult,
  error: null,
};
