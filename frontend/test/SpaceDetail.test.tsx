import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError, type AnalysisStatus, type SpaceDetail as SpaceDetailType } from '../src/api/client';
import i18n from '../src/i18n';
import { renderedDom } from './helpers/domSnapshot';
import SpaceDetail from '../src/pages/SpaceDetail';
import {
  SPACE_ID,
  analyzingStatus,
  appConfig,
  authorizationUnavailableError,
  classComponent,
  componentList,
  credentialsExpiredError,
  dependenciesResult,
  deletingStatus,
  failedStatus,
  failedWithoutMessageStatus,
  flowResult,
  functionComponent,
  notFoundStatus,
  overviewMarkdown,
  readDeniedError,
  readyStatus,
  readyWithOverviewStatus,
  readyWithRefreshHistoryStatus,
  readyWithRelevanceStatus,
  refreshFailedStatus,
  refreshingStatus,
  semanticResults,
  spaceDetail,
} from './fixtures/spaceDetail';

const apiMock = vi.hoisted(() => ({
  getStatus: vi.fn(),
  getSpace: vi.fn(),
  getConfig: vi.fn(),
  listComponents: vi.fn(),
  semanticSearch: vi.fn(),
  findComponent: vi.fn(),
  traceFlow: vi.fn(),
  showDependencies: vi.fn(),
  getOverviewDocument: vi.fn(),
  generateOverview: vi.fn(),
  refreshSpace: vi.fn(),
  deleteSpace: vi.fn(),
}));

vi.mock('../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../src/api/client')>()),
  api: apiMock,
}));

vi.mock('../src/components/MermaidBlock', () => ({
  default: ({ chart }: { chart: string }) => <pre data-testid="mermaid">{chart}</pre>,
}));

const FIXED_NOW = Date.parse('2026-03-01T10:05:00Z');
const POLL_INTERVAL_MS = 5000;

const t = (key: string, options?: Record<string, unknown>) => i18n.t(key, options) as string;

function LocationProbe() {
  const location = useLocation();
  return <output data-testid="location">{`${location.pathname}${location.search}`}</output>;
}

function renderPage(search = '') {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/spaces/${SPACE_ID}${search}`]}>
        <LocationProbe />
        <Routes>
          <Route path="/spaces/:spaceId" element={<SpaceDetail />} />
          <Route path="/" element={<div>Space list page</div>} />
          <Route path="/git-creds" element={<div>Git credentials page</div>} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

type Outcome<Value> = Value | Error;

function resolveWith<Value>(outcome: Outcome<Value>) {
  return () => (outcome instanceof Error ? Promise.reject(outcome) : Promise.resolve(outcome));
}

function arrange({
  status = readyStatus,
  space = spaceDetail,
}: { status?: Outcome<AnalysisStatus>; space?: Outcome<SpaceDetailType> } = {}) {
  apiMock.getStatus.mockImplementation(resolveWith(status));
  apiMock.getSpace.mockImplementation(resolveWith(space));
}

async function expectGolden(name: string) {
  // A progress bar's live announcer gets its percentage after the render, on its own timer.
  await waitFor(
    () => {
      for (const announcer of document.querySelectorAll('[class*="announcer"]')) {
        expect(announcer.textContent?.trim()).not.toMatch(/:$/);
      }
      for (const announcer of document.querySelectorAll('[class*="awsui_announcer"]')) {
        expect(announcer).toHaveTextContent(/%$/);
      }
    },
    { timeout: 5000 },
  );
  await expect(renderedDom(document.body)).toMatchFileSnapshot(`./__snapshots__/SpaceDetail/${name}.html`);
}

function callOrder(...mocks: ReturnType<typeof vi.fn>[]) {
  return mocks.map((mock) => mock.mock.invocationCallOrder[0]);
}

function tabNamed(name: string) {
  return screen.getByRole('tab', { name });
}

async function openTab(user: ReturnType<typeof userEvent.setup>, name: string) {
  await user.click(tabNamed(name));
}

async function advancePolling(times = 1) {
  for (let count = 0; count < times; count += 1) {
    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS);
    });
  }
}

function useFakePollers() {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
}

function headerButton(name: string) {
  // The page header comes first in the DOM; the confirmation dialogs (always mounted) follow.
  return screen.getAllByRole('button', { name })[0];
}

function dialogNamed(headerKey: string) {
  return screen.getByRole('dialog', { name: t(headerKey), hidden: true });
}

const isDialogOpen = (dialog: HTMLElement) => !/awsui_hidden/.test(dialog.className);

async function openedDialog(headerKey: string) {
  const dialog = dialogNamed(headerKey);
  await waitFor(() => expect(isDialogOpen(dialog)).toBe(true));
  return dialog;
}

function stepLabels(stepKeys: string[]) {
  return stepKeys.map((key) => expect.stringContaining(t(`spaceDetail.step.${key}`, { defaultValue: key })));
}

function pipelineRows(table: HTMLElement) {
  return within(table)
    .getAllByRole('row')
    .slice(1)
    .map((row) => row.textContent);
}

const originalDateToLocaleString = Date.prototype.toLocaleString;
const originalDateToLocaleTimeString = Date.prototype.toLocaleTimeString;
const originalNumberToLocaleString = Number.prototype.toLocaleString;

beforeEach(() => {
  // Formatting is pinned to en-US so the golden files do not depend on the machine locale.
  vi.spyOn(Date.prototype, 'toLocaleString').mockImplementation(function (this: Date, _locales, options) {
    return originalDateToLocaleString.call(this, 'en-US', { timeZone: 'UTC', ...options });
  });
  vi.spyOn(Date.prototype, 'toLocaleTimeString').mockImplementation(function (this: Date, _locales, options) {
    return originalDateToLocaleTimeString.call(this, 'en-US', { timeZone: 'UTC', ...options });
  });
  vi.spyOn(Number.prototype, 'toLocaleString').mockImplementation(function (this: number, _locales, options) {
    return originalNumberToLocaleString.call(this, 'en-US', options);
  });
  vi.spyOn(Date, 'now').mockReturnValue(FIXED_NOW);
  Element.prototype.scrollIntoView = vi.fn();

  for (const mock of Object.values(apiMock)) {
    mock.mockReset();
  }
  apiMock.getConfig.mockResolvedValue(appConfig);
  apiMock.listComponents.mockResolvedValue(componentList);
  apiMock.semanticSearch.mockResolvedValue(semanticResults);
  apiMock.findComponent.mockResolvedValue(functionComponent);
  apiMock.traceFlow.mockResolvedValue(flowResult);
  apiMock.showDependencies.mockResolvedValue(dependenciesResult);
  apiMock.getOverviewDocument.mockImplementation((_spaceId: string, key: string) =>
    Promise.resolve(overviewMarkdown[key])
  );
  apiMock.generateOverview.mockResolvedValue({});
  apiMock.refreshSpace.mockResolvedValue({});
  apiMock.deleteSpace.mockResolvedValue({});
  arrange();
});

afterEach(() => {
  vi.useRealTimers();
});

describe('SpaceDetail ready view', () => {
  it('renders_ready_with_four_tabs', async () => {
    renderPage();
    expect(await screen.findByRole('heading', { name: 'Payments Service' })).toBeInTheDocument();

    expect(screen.getAllByRole('tab').map((tab) => tab.textContent)).toEqual([
      t('spaceDetail.tabCodebase'),
      t('spaceDetail.tabOverview'),
      t('spaceDetail.tabSyntactic'),
      t('spaceDetail.tabSemantic'),
    ]);
    expect(tabNamed(t('spaceDetail.tabCodebase'))).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByText(t('common.statusReady'))).toBeInTheDocument();
    expect(screen.getAllByText(t('spaceDetail.private'))).toHaveLength(2);
    expect(screen.getByText('56,789')).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.skippedHeader'))).toBeInTheDocument();
    expect(apiMock.getStatus).toHaveBeenCalledWith(SPACE_ID);
    expect(apiMock.getSpace).toHaveBeenCalledWith(SPACE_ID);
    const [statusCall, spaceCall] = callOrder(apiMock.getStatus, apiMock.getSpace);
    expect(statusCall).toBeLessThan(spaceCall);
    await expectGolden('renders_ready_with_four_tabs');
  });

  it('tab_query_parameter_selects_the_tab', async () => {
    renderPage('?tab=components');
    await screen.findByRole('heading', { name: 'Payments Service' });
    expect(tabNamed(t('spaceDetail.tabSyntactic'))).toHaveAttribute('aria-selected', 'true');
    expect(tabNamed(t('spaceDetail.tabCodebase'))).toHaveAttribute('aria-selected', 'false');
    expect(screen.getByText(t('spaceDetail.emptyComponents'))).toBeInTheDocument();
  });

  it('tab_change_writes_tab_param', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByRole('heading', { name: 'Payments Service' });
    expect(screen.getByTestId('location')).toHaveTextContent(`/spaces/${SPACE_ID}`);
    expect(screen.getByTestId('location')).not.toHaveTextContent('tab=');

    await openTab(user, t('spaceDetail.tabSemantic'));
    expect(screen.getByTestId('location')).toHaveTextContent(`/spaces/${SPACE_ID}?tab=semantic`);

    await openTab(user, t('spaceDetail.tabOverview'));
    expect(screen.getByTestId('location')).toHaveTextContent(`/spaces/${SPACE_ID}?tab=overview-docs`);
  });

  it('token_table_and_business_relevance_render', async () => {
    const user = userEvent.setup();
    arrange({ status: readyWithRelevanceStatus });
    renderPage();
    await screen.findByRole('heading', { name: 'Payments Service' });

    expect(screen.getByText(t('spaceDetail.tokenTitle'))).toBeInTheDocument();
    expect(screen.getByText('(3)')).toBeInTheDocument();
    expect(screen.getAllByText(t('spaceDetail.tokenOp.space_creation'))).toHaveLength(2);
    expect(screen.getByText(t('spaceDetail.tokenOp.space_overview') + ' (manual)')).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.bedrockPricing'))).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.tokenOlderRuns'))).toBeInTheDocument();

    expect(screen.getByText(t('spaceDetail.bcHeader'))).toBeInTheDocument();
    expect(
      screen.getByText(t('spaceDetail.tierConsidered', { considered: 12, total: 14 }), { exact: false })
    ).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.tierLowOmitted'), { exact: false })).toBeInTheDocument();
    expect(screen.getByText('invoice')).toBeInTheDocument();

    await openTab(user, t('spaceDetail.tabSyntactic'));
    await user.click(screen.getByRole('button', { name: t('spaceDetail.search') }));
    const resultsTable = await screen.findByRole('table');
    expect(within(resultsTable).getByText(t('spaceDetail.businessRelevance'))).toBeInTheDocument();
    expect(within(resultsTable).getByText('high')).toBeInTheDocument();
    expect(within(resultsTable).getByText('moves money')).toBeInTheDocument();
    expect(within(resultsTable).queryByText('third reason')).not.toBeInTheDocument();
    await expectGolden('token_table_and_business_relevance_render');
  });

  it('hides_business_relevance_unless_the_space_opted_in', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByRole('heading', { name: 'Payments Service' });
    await openTab(user, t('spaceDetail.tabSyntactic'));
    await user.click(screen.getByRole('button', { name: t('spaceDetail.search') }));
    const resultsTable = await screen.findByRole('table');
    await within(resultsTable).findByText('charge');
    expect(within(resultsTable).queryByText(t('spaceDetail.businessRelevance'))).not.toBeInTheDocument();
  });

  it('shows_pipeline_history_summary_and_stale_banners', async () => {
    arrange({ status: readyWithRefreshHistoryStatus });
    renderPage();
    await screen.findByRole('heading', { name: 'Payments Service' });

    expect(screen.getByText(t('spaceDetail.lastRefresh'))).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.filesSummary', { added: 1, modified: 2, removed: 3 }))).toBeInTheDocument();
    expect(screen.getByText('1m 15s')).toBeInTheDocument();
    expect(screen.getByText('Refresh finished with a warning')).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.staleOverviews'))).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.vectorOpsFailed', { count: 2 }))).toBeInTheDocument();
    expect(screen.getByText('component-b')).toBeInTheDocument();
    expect(screen.getByText(/Space refresh - 1 \(Mar 3, 2026, 08:00 AM UTC\)/)).toBeInTheDocument();
    expect(screen.getByText(/Initial space creation \(Mar 1, 2026, 10:00 AM UTC\)/)).toBeInTheDocument();
    await expectGolden('shows_pipeline_history_summary_and_stale_banners');
  });

  it('stale_banner_regenerates_the_overview_in_the_chosen_language', async () => {
    const user = userEvent.setup();
    arrange({ status: readyWithRefreshHistoryStatus });
    renderPage();
    await screen.findByText(t('spaceDetail.staleOverviews'));

    await user.click(screen.getByRole('button', { name: t('spaceDetail.overviewLanguageLabel') }));
    await user.click(await screen.findByRole('menuitemcheckbox', { name: /Japanese/ }));

    await waitFor(() => expect(apiMock.generateOverview).toHaveBeenCalledWith(SPACE_ID, 'ja'));
    await waitFor(() => expect(apiMock.getStatus).toHaveBeenCalledTimes(2));
  });
});

describe('SpaceDetail status views', () => {
  it('analyzing_shows_pipeline_steps', async () => {
    arrange({ status: analyzingStatus });
    renderPage();
    expect(await screen.findByText(t('spaceDetail.analysisInProgress'))).toBeInTheDocument();

    const [stepsTable] = screen.getAllByRole('table');
    expect(pipelineRows(stepsTable)).toEqual([
      expect.stringContaining(t('spaceDetail.step.clone')),
      expect.stringContaining(t('spaceDetail.step.extract')),
      expect.stringContaining(t('spaceDetail.step.analyze')),
      expect.stringContaining(t('spaceDetail.step.save')),
    ]);
    expect(pipelineRows(stepsTable)[0]).toContain('10:00:00 AM UTC');
    expect(pipelineRows(stepsTable)[2]).toContain('3m 40s');
    expect(screen.getByText(t('spaceDetail.summarizedProgress', { done: 10, total: 40 }))).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.repoScale'))).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.autoRefresh5'))).toBeInTheDocument();
    expect(apiMock.getSpace).not.toHaveBeenCalled();
    await expectGolden('analyzing_shows_pipeline_steps');
  });

  it('analyzing_polls_every_five_seconds_until_ready', async () => {
    useFakePollers();
    apiMock.getStatus
      .mockResolvedValueOnce(analyzingStatus)
      .mockResolvedValue(readyStatus);
    renderPage();
    await screen.findByText(t('spaceDetail.analysisInProgress'));
    expect(apiMock.getStatus).toHaveBeenCalledTimes(1);

    await act(async () => {
      await vi.advanceTimersByTimeAsync(POLL_INTERVAL_MS - 1);
    });
    expect(apiMock.getStatus).toHaveBeenCalledTimes(1);
    await act(async () => {
      await vi.advanceTimersByTimeAsync(1);
    });
    expect(apiMock.getStatus).toHaveBeenCalledTimes(2);
    expect(apiMock.getSpace).toHaveBeenCalledTimes(1);
    expect(await screen.findByRole('heading', { name: 'Payments Service' })).toBeInTheDocument();

    await advancePolling();
    expect(apiMock.getStatus).toHaveBeenCalledTimes(2);
  });

  it('refreshing_disables_writes_and_shows_banner', async () => {
    const user = userEvent.setup();
    arrange({ status: refreshingStatus });
    renderPage();
    expect(await screen.findByText(t('spaceDetail.refreshInProgress'))).toBeInTheDocument();

    expect(screen.getByText(t('common.statusRefreshing'))).toBeInTheDocument();
    expect(screen.getByRole('button', { name: t('spaceDetail.refreshSpace') })).toBeDisabled();
    expect(headerButton(t('spaceDetail.delete'))).toBeDisabled();
    expect(
      screen.getByText(t('spaceDetail.refreshSnapshotNote', { commit: ' (0123456)' }))
    ).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.summarizedChanged', { done: 2, total: 8 }))).toBeInTheDocument();

    const refreshSteps = screen
      .getAllByRole('table')
      .find((table) => within(table).queryByText(t('spaceDetail.step.refresh_diff')));
    expect(pipelineRows(refreshSteps!)).toEqual(
      stepLabels([
        'clone', 'refresh_diff', 'vector_upserts', 'vector_deletes', 'stage_kb', 'commit_kb',
        'invalidate_caches', 'mark_overviews_stale',
      ])
    );
    expect(apiMock.refreshSpace).not.toHaveBeenCalled();
    await user.click(screen.getByRole('button', { name: t('spaceDetail.refreshSpace') }));
    expect(apiMock.refreshSpace).not.toHaveBeenCalled();
    await expectGolden('refreshing_disables_writes_and_shows_banner');
  });

  it('refresh_without_snapshot_shows_pipeline_view_and_load_error', async () => {
    arrange({ status: refreshingStatus, space: new Error('boom') });
    renderPage();
    expect(await screen.findByText(t('spaceDetail.refreshInProgress'))).toBeInTheDocument();
    expect(await screen.findByText(t('spaceDetail.errLoadSpace', { message: 'boom' }))).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.step.refresh_diff'))).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.autoRefresh5'))).toBeInTheDocument();
    await expectGolden('refresh_without_snapshot_shows_pipeline_view_and_load_error');
  });

  it('refresh_failed_shows_banner_and_content', async () => {
    arrange({ status: refreshFailedStatus });
    renderPage();
    expect(await screen.findByRole('heading', { name: 'Payments Service' })).toBeInTheDocument();

    expect(screen.getAllByText(t('spaceDetail.refreshFailed'))).toHaveLength(2);
    expect(screen.getByText(t('spaceDetail.refreshFailedNote'))).toBeInTheDocument();
    expect(screen.getByText(/Refresh crashed:/)).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.vectorOpsFailed', { count: 1 }))).toBeInTheDocument();
    expect(screen.getByText('component-a')).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.codebaseStatistics'))).toBeInTheDocument();
    expect(screen.getByRole('button', { name: t('spaceDetail.refreshSpace') })).toBeEnabled();
    const failedRunTable = screen
      .getAllByRole('table')
      .find((table) => within(table).queryByText(t('spaceDetail.step.refresh_diff')));
    expect(pipelineRows(failedRunTable!)).toEqual(stepLabels(['clone', 'refresh_diff']));
    await expectGolden('refresh_failed_shows_banner_and_content');
  });

  it('failed_view', async () => {
    arrange({ status: failedStatus });
    renderPage();
    expect(await screen.findByText(t('spaceDetail.analysisFailed'))).toBeInTheDocument();
    expect(screen.getByText('Clone failed: repository not found')).toBeInTheDocument();
    expect(screen.getByText(t('common.statusFailed'))).toBeInTheDocument();
    expect(apiMock.getSpace).not.toHaveBeenCalled();
    await expectGolden('failed_view');
  });

  it('failed_view_shows_the_tokens_the_failed_analysis_used', async () => {
    arrange({
      status: {
        ...failedStatus,
        token_usage: {
          space_creation: {
            generated_at: '2026-03-01T10:05:00Z',
            by_model: { 'model-a': { input: 1200, output: 34 } },
            totals: { input: 1200, output: 34, total: 1234 },
          },
        },
      },
    });
    renderPage();

    expect(await screen.findByText(t('spaceDetail.tokenTitle'))).toBeInTheDocument();
    expect(screen.getByText('1,234')).toBeInTheDocument();
  });

  it('failed_view_without_error_text_shows_generic_body', async () => {
    arrange({ status: failedWithoutMessageStatus });
    renderPage();
    expect(await screen.findByText(t('spaceDetail.analysisFailedBody'))).toBeInTheDocument();
  });

  it('deleting_view_then_navigates_home_on_not_found', async () => {
    useFakePollers();
    apiMock.getStatus
      .mockResolvedValueOnce(deletingStatus)
      .mockResolvedValue(notFoundStatus);
    renderPage();
    expect(await screen.findByText(t('spaceDetail.deletingStatus'))).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.deletingNote'))).toBeInTheDocument();
    await expectGolden('deleting_view_then_navigates_home_on_not_found');

    await advancePolling();
    expect(await screen.findByText('Space list page')).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent(/^\/$/);
  });

  it('not_found_view', async () => {
    arrange({ status: notFoundStatus });
    renderPage();
    expect(await screen.findByText(t('spaceDetail.spaceNotFound'))).toBeInTheDocument();
    expect(screen.getByTestId('location')).toHaveTextContent(`/spaces/${SPACE_ID}`);
    await expectGolden('not_found_view');

    await userEvent.setup().click(screen.getByRole('button', { name: t('spaceDetail.backToSpaces') }));
    expect(await screen.findByText('Space list page')).toBeInTheDocument();
  });

  it('read_denied_view', async () => {
    useFakePollers();
    arrange({ status: readDeniedError });
    renderPage();
    expect(await screen.findByText(t('spaceDetail.accessDeniedHeader'))).toBeInTheDocument();
    expect(screen.getByText('You cannot read this space.')).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: t('spaceDetail.gitCredentials') })).not.toBeInTheDocument();
    await expectGolden('read_denied_view');

    await advancePolling(2);
    expect(apiMock.getStatus).toHaveBeenCalledTimes(1);
  });

  it('expired_credentials_link_to_git_credentials', async () => {
    arrange({ status: credentialsExpiredError });
    renderPage();
    expect(await screen.findByText(t('spaceDetail.accessExpiredHeader'))).toBeInTheDocument();
    await userEvent.setup().click(screen.getByRole('button', { name: t('spaceDetail.gitCredentials') }));
    expect(await screen.findByText('Git credentials page')).toBeInTheDocument();
  });

  it('status_unavailable_retries', async () => {
    useFakePollers();
    apiMock.getStatus
      .mockRejectedValueOnce(authorizationUnavailableError)
      .mockResolvedValue(analyzingStatus);
    renderPage();
    expect(await screen.findByText(t('spaceDetail.gitPermHeader'))).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.gitProviderUnreachable'))).toBeInTheDocument();
    await expectGolden('status_unavailable_retries');

    await advancePolling();
    expect(apiMock.getStatus).toHaveBeenCalledTimes(2);
    expect(await screen.findByText(t('spaceDetail.analysisInProgress'))).toBeInTheDocument();
  });

  it('status_unavailable_retry_button_reloads_status', async () => {
    apiMock.getStatus
      .mockRejectedValueOnce(authorizationUnavailableError)
      .mockResolvedValue(analyzingStatus);
    renderPage();
    await userEvent.setup().click(await screen.findByRole('button', { name: t('spaceDetail.retry') }));
    expect(await screen.findByText(t('spaceDetail.analysisInProgress'))).toBeInTheDocument();
    expect(apiMock.getStatus).toHaveBeenCalledTimes(2);
  });

  it.each(['on its own', 'on a click'])(
    'status_unavailable_recovery_to_ready_loads_the_space %s',
    async (how) => {
      useFakePollers();
      apiMock.getStatus
        .mockRejectedValueOnce(authorizationUnavailableError)
        .mockResolvedValue(readyStatus);
      renderPage();
      await screen.findByText(t('spaceDetail.gitPermHeader'));

      if (how === 'on its own') await advancePolling(2);
      else await userEvent.setup().click(screen.getByRole('button', { name: t('spaceDetail.retry') }));

      expect(await screen.findByRole('heading', { name: 'Payments Service' })).toBeInTheDocument();
      expect(apiMock.getStatus).toHaveBeenCalledTimes(2);
      expect(apiMock.getSpace).toHaveBeenCalledTimes(1);
      expect(screen.queryByText(t('spaceDetail.gitPermHeader'))).not.toBeInTheDocument();
      await expectGolden('status_unavailable_recovery_to_ready_loads_the_space');
    }
  );

  it('space_unavailable_retries_the_detail_load', async () => {
    useFakePollers();
    apiMock.getSpace
      .mockRejectedValueOnce(authorizationUnavailableError)
      .mockResolvedValue(spaceDetail);
    renderPage();
    expect(await screen.findByText(t('spaceDetail.gitProviderUnreachable'))).toBeInTheDocument();
    await expectGolden('space_unavailable_retries_the_detail_load');

    await advancePolling();
    expect(apiMock.getSpace).toHaveBeenCalledTimes(2);
    expect(await screen.findByRole('heading', { name: 'Payments Service' })).toBeInTheDocument();
    expect(apiMock.getStatus).toHaveBeenCalledTimes(1);
  });

  it('shows_a_spinner_while_loading', async () => {
    apiMock.getStatus.mockReturnValue(new Promise(() => {}));
    renderPage();
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
    expect(screen.queryByRole('heading')).not.toBeInTheDocument();
    await expectGolden('shows_a_spinner_while_loading');
  });
});

describe('SpaceDetail actions', () => {
  it('delete_confirm_flow', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByRole('heading', { name: 'Payments Service' });
    expect(isDialogOpen(dialogNamed('spaceDetail.deleteHeader'))).toBe(false);
    await user.click(headerButton(t('spaceDetail.delete')));

    const dialog = await openedDialog('spaceDetail.deleteHeader');
    expect(within(dialog).getByText(t('spaceDetail.deleteWarning'), { exact: false })).toBeInTheDocument();
    await expectGolden('delete_confirm_flow');

    await user.click(within(dialog).getByRole('button', { name: t('common.cancel') }));
    await waitFor(() => expect(isDialogOpen(dialog)).toBe(false));
    expect(apiMock.deleteSpace).not.toHaveBeenCalled();

    await user.click(headerButton(t('spaceDetail.delete')));
    await openedDialog('spaceDetail.deleteHeader');
    await user.click(within(dialog).getByRole('button', { name: t('spaceDetail.delete') }));
    await waitFor(() => expect(apiMock.deleteSpace).toHaveBeenCalledWith(SPACE_ID));
    expect(await screen.findByText('Space list page')).toBeInTheDocument();
  });

  it('delete_failure_closes_the_dialog_and_flashes_the_error', async () => {
    const user = userEvent.setup();
    apiMock.deleteSpace.mockRejectedValue(new Error('nope'));
    renderPage();
    await screen.findByRole('heading', { name: 'Payments Service' });
    await user.click(headerButton(t('spaceDetail.delete')));
    const dialog = await openedDialog('spaceDetail.deleteHeader');
    await user.click(within(dialog).getByRole('button', { name: t('spaceDetail.delete') }));

    expect(await screen.findByText(t('spaceDetail.errDeleteFailed', { message: 'nope' }))).toBeInTheDocument();
    await waitFor(() => expect(isDialogOpen(dialog)).toBe(false));
    expect(screen.getByTestId('location')).toHaveTextContent(`/spaces/${SPACE_ID}`);
  });

  it('delete_authorization_failure_shows_the_server_message', async () => {
    const user = userEvent.setup();
    apiMock.deleteSpace.mockRejectedValue(new ApiError(403, { error: 'write_denied', message: 'Writes are not allowed.' }));
    renderPage();
    await screen.findByRole('heading', { name: 'Payments Service' });
    await user.click(headerButton(t('spaceDetail.delete')));
    const dialog = await openedDialog('spaceDetail.deleteHeader');
    await user.click(within(dialog).getByRole('button', { name: t('spaceDetail.delete') }));
    expect(await screen.findByText('Writes are not allowed.')).toBeInTheDocument();
  });

  it('refresh_confirm_flow', async () => {
    const user = userEvent.setup();
    apiMock.getConfig.mockResolvedValue({ ...appConfig, exclude_patterns: ['vendor/**'] });
    renderPage();
    await screen.findByRole('heading', { name: 'Payments Service' });
    await waitFor(() => expect(apiMock.getConfig).toHaveBeenCalled());
    await act(async () => {});

    await user.click(screen.getByRole('button', { name: t('spaceDetail.refreshSpace') }));
    const dialog = await openedDialog('spaceDetail.refreshConfirmHeader');
    expect(within(dialog).getByText(t('spaceDetail.refreshConfirmBody'))).toBeInTheDocument();
    expect(apiMock.refreshSpace).not.toHaveBeenCalled();
    await expectGolden('refresh_confirm_flow');

    await user.click(within(dialog).getByRole('button', { name: t('spaceDetail.refreshWithOriginal') }));
    await waitFor(() => expect(apiMock.refreshSpace).toHaveBeenCalledWith(SPACE_ID));
    await waitFor(() => expect(apiMock.getStatus).toHaveBeenCalledTimes(2));
    expect(callOrder(apiMock.refreshSpace)[0]).toBeLessThan(apiMock.getStatus.mock.invocationCallOrder[1]);
    expect(isDialogOpen(dialog)).toBe(false);
  });

  it('refresh_without_pattern_difference_skips_the_confirmation', async () => {
    const user = userEvent.setup();
    renderPage();
    await screen.findByRole('heading', { name: 'Payments Service' });
    await act(async () => {});

    await user.click(screen.getByRole('button', { name: t('spaceDetail.refreshSpace') }));
    await waitFor(() => expect(apiMock.refreshSpace).toHaveBeenCalledWith(SPACE_ID));
    expect(isDialogOpen(dialogNamed('spaceDetail.refreshConfirmHeader'))).toBe(false);
  });

  it.each([
    ['the space is busy', 'Space "sp-1" is busy', t('spaceDetail.errRefreshBusy')],
    ['the space is upload-sourced', 'upload-sourced spaces cannot refresh', t('spaceDetail.errRefreshUploadUnsupported')],
    ['anything else fails', 'kaboom', t('spaceDetail.errRefreshFailed', { message: 'kaboom' })],
  ])('refresh_failure_flashes_a_message_when_%s', async (_label, serverMessage, expected) => {
    apiMock.refreshSpace.mockRejectedValue(new Error(serverMessage));
    renderPage();
    await screen.findByRole('heading', { name: 'Payments Service' });
    await act(async () => {});
    await userEvent.setup().click(screen.getByRole('button', { name: t('spaceDetail.refreshSpace') }));
    expect(await screen.findByText(expected)).toBeInTheDocument();
  });
});

describe('SpaceDetail explorer', () => {
  it('component_search_calls_api_in_order', async () => {
    const user = userEvent.setup();
    apiMock.findComponent.mockResolvedValue(functionComponent);
    renderPage('?tab=components');
    await screen.findByRole('heading', { name: 'Payments Service' });

    await user.type(screen.getByPlaceholderText(t('spaceDetail.patternPlaceholder')), '  pay*  ');
    await user.click(screen.getByRole('button', { name: t('spaceDetail.search') }));
    expect(apiMock.listComponents).toHaveBeenCalledWith(SPACE_ID, { pattern: 'pay*' });
    expect(await screen.findByText('(2)')).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: 'charge' }));
    expect(apiMock.findComponent).toHaveBeenCalledWith(SPACE_ID, 'pay.charge');
    expect(await screen.findByText(t('spaceDetail.documentation'))).toBeInTheDocument();
    expect(screen.getByText('Charges a card.')).toBeInTheDocument();
    expect(screen.getByText('Charges the customer.')).toBeInTheDocument();
    await waitFor(() =>
      expect(Element.prototype.scrollIntoView).toHaveBeenCalledWith({ behavior: 'smooth', block: 'start' })
    );

    await user.click(screen.getByRole('button', { name: t('spaceDetail.traceFlow') }));
    expect(apiMock.traceFlow).toHaveBeenCalledWith(SPACE_ID, 'pay.charge');
    expect(await screen.findByText(t('spaceDetail.executionFlow', { count: 2 }))).toBeInTheDocument();
    expect(screen.getByText(/1\. charge → Ledger/)).toBeInTheDocument();
    expect(screen.getByText(/2\.\s+Ledger → pay\.write/)).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: t('spaceDetail.showDependencies') }));
    expect(apiMock.showDependencies).toHaveBeenCalledWith(SPACE_ID, 'pay.charge');
    expect(await screen.findByText(t('spaceDetail.directDependencies', { count: 2 }))).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.dependents', { count: 1 }))).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.coupling', { value: 'medium' }))).toBeInTheDocument();

    const order = callOrder(apiMock.listComponents, apiMock.findComponent, apiMock.traceFlow, apiMock.showDependencies);
    expect(order).toEqual([...order].sort((first, second) => first - second));
    await expectGolden('component_search_calls_api_in_order');
  });

  it('component_search_passes_the_type_filter', async () => {
    const user = userEvent.setup();
    renderPage('?tab=components');
    await screen.findByRole('heading', { name: 'Payments Service' });

    await user.click(screen.getByRole('button', { name: new RegExp(t('spaceDetail.typeAll')) }));
    await user.click(await screen.findByRole('option', { name: t('spaceDetail.typeClasses') }));
    await user.click(screen.getByRole('button', { name: t('spaceDetail.search') }));

    expect(apiMock.listComponents).toHaveBeenCalledWith(SPACE_ID, { type: 'class' });
  });

  it('component_search_shows_empty_states_and_errors', async () => {
    const user = userEvent.setup();
    apiMock.listComponents.mockResolvedValueOnce([]).mockRejectedValueOnce(new Error('index down'));
    renderPage('?tab=components');
    await screen.findByRole('heading', { name: 'Payments Service' });

    await user.type(screen.getByPlaceholderText(t('spaceDetail.patternPlaceholder')), 'zzz{Enter}');
    expect(await screen.findByText(t('spaceDetail.emptyComponentsNoMatch', { pattern: 'zzz' }))).toBeInTheDocument();

    await user.click(screen.getByRole('button', { name: t('spaceDetail.search') }));
    expect(await screen.findByText(t('spaceDetail.errComponentSearch', { message: 'index down' }))).toBeInTheDocument();
  });

  it('non_callable_component_disables_flow_and_dependencies', async () => {
    const user = userEvent.setup();
    apiMock.findComponent.mockResolvedValue(classComponent);
    renderPage('?tab=components');
    await screen.findByRole('heading', { name: 'Payments Service' });
    await user.click(screen.getByRole('button', { name: t('spaceDetail.search') }));
    await user.click(await screen.findByRole('button', { name: 'pay.Ledger' }));

    expect(apiMock.findComponent).toHaveBeenCalledWith(SPACE_ID, 'pay.Ledger');
    await screen.findByText(t('spaceDetail.location'));
    expect(screen.getByRole('button', { name: t('spaceDetail.traceFlow') })).toHaveAttribute('aria-disabled', 'true');
    expect(screen.getByRole('button', { name: t('spaceDetail.showDependencies') })).toHaveAttribute(
      'aria-disabled',
      'true'
    );
    expect(screen.queryByText(t('spaceDetail.viewCode'))).not.toBeInTheDocument();
  });

  it('component_detail_failures_are_flashed', async () => {
    const user = userEvent.setup();
    apiMock.findComponent.mockRejectedValueOnce(new Error('gone'));
    renderPage('?tab=components');
    await screen.findByRole('heading', { name: 'Payments Service' });
    await user.click(screen.getByRole('button', { name: t('spaceDetail.search') }));
    await user.click(await screen.findByRole('button', { name: 'charge' }));
    expect(await screen.findByText(t('spaceDetail.errLoadComponent', { message: 'gone' }))).toBeInTheDocument();

    apiMock.findComponent.mockResolvedValue(functionComponent);
    apiMock.traceFlow.mockRejectedValueOnce(new Error('no flow'));
    apiMock.showDependencies.mockRejectedValueOnce(new Error('no deps'));
    await user.click(screen.getByRole('button', { name: 'charge' }));
    await user.click(await screen.findByRole('button', { name: t('spaceDetail.traceFlow') }));
    expect(await screen.findByText(t('spaceDetail.errFlowTrace', { message: 'no flow' }))).toBeInTheDocument();
    await user.click(screen.getByRole('button', { name: t('spaceDetail.showDependencies') }));
    expect(await screen.findByText(t('spaceDetail.errDependencies', { message: 'no deps' }))).toBeInTheDocument();
  });

  it('source_code_viewer_shows_the_selected_component_source', async () => {
    const user = userEvent.setup();
    renderPage('?tab=components');
    await screen.findByRole('heading', { name: 'Payments Service' });
    await user.click(screen.getByRole('button', { name: t('spaceDetail.search') }));
    await user.click(await screen.findByRole('button', { name: 'charge' }));
    await screen.findByText(t('spaceDetail.viewCode'));

    expect(screen.getByText('pay/charge.py:10-40')).toBeInTheDocument();
    expect(screen.getByRole('button', { name: t('spaceDetail.copyCode') })).toBeInTheDocument();
    expect(document.querySelector('.source-viewer__gutter')).toHaveTextContent(/^10\s+11$/);
    expect(document.querySelector('.source-viewer__code')).toHaveTextContent('return amount');
  });

  it('semantic_search_uses_top_k', async () => {
    const user = userEvent.setup();
    renderPage('?tab=semantic');
    await screen.findByRole('heading', { name: 'Payments Service' });

    const topK = screen.getByRole('spinbutton', { name: t('spaceDetail.topK') });
    await waitFor(() => expect(topK).toHaveValue(appConfig.default_top_k));

    await user.type(screen.getByPlaceholderText(t('spaceDetail.queryPlaceholder')), ' charge money ');
    await user.click(screen.getByRole('button', { name: t('spaceDetail.searchVectors') }));
    expect(apiMock.semanticSearch).toHaveBeenCalledWith(SPACE_ID, 'charge money', appConfig.default_top_k);
    expect(await screen.findByText('(1)')).toBeInTheDocument();
    expect(screen.getByText('Charges a card')).toBeInTheDocument();

    await user.clear(topK);
    await user.type(topK, '25');
    await user.click(screen.getByRole('button', { name: t('spaceDetail.searchVectors') }));
    await waitFor(() => expect(apiMock.semanticSearch).toHaveBeenLastCalledWith(SPACE_ID, 'charge money', 25));

    await user.clear(topK);
    await user.click(screen.getByRole('button', { name: t('spaceDetail.searchVectors') }));
    await waitFor(() =>
      expect(apiMock.semanticSearch).toHaveBeenLastCalledWith(SPACE_ID, 'charge money', appConfig.default_top_k)
    );
    await expectGolden('semantic_search_uses_top_k');
  });

  it('semantic_search_ignores_an_empty_query_and_reports_errors', async () => {
    const user = userEvent.setup();
    apiMock.semanticSearch.mockRejectedValueOnce(new Error('vectors down'));
    renderPage('?tab=semantic');
    await screen.findByRole('heading', { name: 'Payments Service' });

    await user.click(screen.getByRole('button', { name: t('spaceDetail.searchVectors') }));
    expect(apiMock.semanticSearch).not.toHaveBeenCalled();
    expect(screen.getByText(t('spaceDetail.emptyVectors'))).toBeInTheDocument();

    await user.type(screen.getByPlaceholderText(t('spaceDetail.queryPlaceholder')), 'x{Enter}');
    expect(await screen.findByText(t('spaceDetail.errSemanticSearch', { message: 'vectors down' }))).toBeInTheDocument();
  });

  it('semantic_selection_keeps_its_own_detail_panel', async () => {
    const user = userEvent.setup();
    renderPage('?tab=semantic');
    await screen.findByRole('heading', { name: 'Payments Service' });

    await user.type(screen.getByPlaceholderText(t('spaceDetail.queryPlaceholder')), 'charge{Enter}');
    await user.click(await screen.findByRole('button', { name: 'charge' }));
    expect(apiMock.findComponent).toHaveBeenCalledWith(SPACE_ID, 'pay.charge');
    await screen.findByText(t('spaceDetail.location'));
    await user.click(screen.getByRole('button', { name: t('spaceDetail.traceFlow') }));
    expect(apiMock.traceFlow).toHaveBeenCalledWith(SPACE_ID, 'pay.charge');

    await openTab(user, t('spaceDetail.tabSyntactic'));
    expect(screen.queryByText(t('spaceDetail.location'))).not.toBeInTheDocument();
  });
});

describe('SpaceDetail overview', () => {
  it('overview_tab_without_documents_offers_generation', async () => {
    const user = userEvent.setup();
    renderPage('?tab=overview-docs');
    await screen.findByRole('heading', { name: 'Payments Service' });
    expect(screen.getByText(t('spaceDetail.overviewExplain'))).toBeInTheDocument();
    await expectGolden('overview_tab_without_documents_offers_generation');

    await user.click(screen.getByRole('button', { name: t('spaceDetail.overviewLanguageLabel') }));
    expect(await screen.findByRole('menuitem', { name: t('spaceDetail.generateInLanguage', { language: 'Korean' }) })).toBeInTheDocument();
    await user.click(screen.getByRole('menuitem', { name: t('spaceDetail.generateInLanguage', { language: 'English' }) }));

    await waitFor(() => expect(apiMock.generateOverview).toHaveBeenCalledWith(SPACE_ID, 'en'));
    await waitFor(() => expect(apiMock.getStatus).toHaveBeenCalledTimes(2));
  });

  it('overview_generation_is_disabled_by_the_instance_config', async () => {
    apiMock.getConfig.mockResolvedValue({ ...appConfig, overview_generation_enabled: false });
    renderPage('?tab=overview-docs');
    await screen.findByRole('heading', { name: 'Payments Service' });
    await act(async () => {});
    expect(screen.getByRole('button', { name: t('spaceDetail.overviewLanguageLabel') })).toHaveAttribute(
      'aria-disabled',
      'true'
    );
  });

  it('overview_generating_shows_progress_and_polls', async () => {
    useFakePollers();
    arrange({
      status: { ...readyStatus, overview_status: 'in_progress', overview_done: 2, overview_total: 5, overview_percent: 40 },
    });
    renderPage('?tab=overview-docs');
    await screen.findByRole('heading', { name: 'Payments Service' });
    expect(
      screen.getByText(
        t('spaceDetail.generatingStep', { step: t('spaceDetail.overviewStep.applicationArchitecture'), done: 2, total: 5 })
      )
    ).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.overviewWaitNote'))).toBeInTheDocument();
    await expectGolden('overview_generating_shows_progress_and_polls');

    await advancePolling();
    expect(apiMock.getStatus.mock.calls.length).toBeGreaterThanOrEqual(2);
  });

  it('overview_generate_menu', async () => {
    const user = userEvent.setup();
    arrange({ status: readyWithOverviewStatus });
    renderPage('?tab=overview-docs');
    expect(await screen.findByRole('heading', { name: t('spaceDetail.spaceOverview') })).toBeInTheDocument();

    await waitFor(() => expect(apiMock.getOverviewDocument).toHaveBeenCalledTimes(3));
    expect(apiMock.getOverviewDocument.mock.calls).toEqual([
      [SPACE_ID, 'business_overview'],
      [SPACE_ID, 'application_architecture'],
      [SPACE_ID, 'technology_stack'],
    ]);
    expect(await screen.findByText('merchants')).toBeInTheDocument();
    expect(screen.queryByRole('heading', { level: 1, name: 'Business Overview' })).not.toBeInTheDocument();
    await expectGolden('overview_generate_menu');

    await user.click(screen.getByRole('button', { name: t('spaceDetail.viewDoc', { title: 'Technology Stack' }) }));
    expect(await screen.findByText('Python and TypeScript.')).toBeInTheDocument();
    expect(apiMock.getOverviewDocument).toHaveBeenCalledTimes(3);

    await user.click(screen.getByRole('button', { name: t('spaceDetail.overviewLanguageLabel') }));
    const menuItem = await screen.findByRole('menuitemcheckbox', { name: t('spaceDetail.regenerateInLanguage', { language: 'Korean' }) });
    expect(screen.getByRole('menuitemcheckbox', { name: t('spaceDetail.regenerateInLanguage', { language: 'English' }) })).toBeChecked();
    await user.click(menuItem);

    await waitFor(() => expect(apiMock.generateOverview).toHaveBeenCalledWith(SPACE_ID, 'ko'));
    await waitFor(() => expect(apiMock.getStatus).toHaveBeenCalledTimes(2));
    await waitFor(() => expect(apiMock.getOverviewDocument.mock.calls.length).toBeGreaterThan(3));
  });

  it('overview_copy_as_markdown_combines_every_document', async () => {
    arrange({ status: readyWithOverviewStatus });
    renderPage('?tab=overview-docs');
    await screen.findByText('merchants');
    const copyButton = screen.getByRole('button', { name: t('spaceDetail.copyAsMarkdown') });
    await waitFor(() => expect(copyButton).toBeEnabled());

    const user = userEvent.setup();
    const writeText = vi.spyOn(navigator.clipboard, 'writeText').mockResolvedValue(undefined);
    await user.click(copyButton);
    expect(writeText).toHaveBeenCalledWith(
      [
        `# ${t('spaceDetail.combinedTitle', { name: 'Payments Service' })}`,
        '',
        '## Business Overview',
        '',
        'Payments for **merchants**.',
        '',
        '## Application Architecture',
        '',
        'Layered services.',
        '',
        '## Technology Stack',
        '',
        'Python and TypeScript.',
        '',
      ].join('\n')
    );
  });

  it('overview_document_load_failure_can_be_retried', async () => {
    const user = userEvent.setup();
    apiMock.getOverviewDocument.mockImplementation((_spaceId: string, key: string) =>
      key === 'business_overview' ? Promise.reject(new Error('s3 down')) : Promise.resolve(overviewMarkdown[key])
    );
    arrange({ status: readyWithOverviewStatus });
    renderPage('?tab=overview-docs');

    expect(await screen.findByText(t('spaceDetail.errLoadOverviewDoc', { message: 's3 down' }))).toBeInTheDocument();
    expect(await screen.findByText(t('spaceDetail.loadDocFailed'))).toBeInTheDocument();
    const attemptsBeforeRetry = apiMock.getOverviewDocument.mock.calls.filter(([, key]) => key === 'business_overview').length;
    expect(attemptsBeforeRetry).toBe(1);

    apiMock.getOverviewDocument.mockImplementation((_spaceId: string, key: string) => Promise.resolve(overviewMarkdown[key]));
    await user.click(screen.getByRole('button', { name: t('spaceDetail.tryAgain') }));
    expect(await screen.findByText('merchants')).toBeInTheDocument();
  });

  it('overview_regeneration_failure_is_flashed', async () => {
    const user = userEvent.setup();
    apiMock.generateOverview.mockRejectedValue(new Error('quota'));
    renderPage('?tab=overview-docs');
    await screen.findByRole('heading', { name: 'Payments Service' });
    await user.click(screen.getByRole('button', { name: t('spaceDetail.overviewLanguageLabel') }));
    await user.click(await screen.findByRole('menuitem', { name: t('spaceDetail.generateInLanguage', { language: 'Japanese' }) }));
    expect(await screen.findByText(t('spaceDetail.errStartOverview', { message: 'quota' }))).toBeInTheDocument();
  });

  it('overview_markdown_renders_mermaid_blocks_through_the_mermaid_component', async () => {
    apiMock.getOverviewDocument.mockResolvedValue('# T\n\n```mermaid\ngraph TD; A-->B\n```\n');
    arrange({ status: readyWithOverviewStatus });
    renderPage('?tab=overview-docs');
    expect(await screen.findByTestId('mermaid')).toHaveTextContent('graph TD; A-->B');
  });
});

describe('a space with nothing to show yet', () => {
  it('says a pending upload is waiting, and follows it once the analysis starts', async () => {
    useFakePollers();
    arrange({ status: { space_id: SPACE_ID, space_name: 'Payments Service', status: 'PENDING_UPLOAD' } });
    renderPage();

    expect(await screen.findByText(t('spaceDetail.pendingUpload'))).toBeInTheDocument();
    expect(screen.getByText(t('common.statusPendingUpload'))).toBeInTheDocument();
    expect(apiMock.getSpace).not.toHaveBeenCalled();

    arrange({ status: analyzingStatus });
    await advancePolling();

    expect(screen.getByText(t('spaceDetail.analysisInProgress'))).toBeInTheDocument();
  });

  it('shows why the status could not be read, and offers a retry', async () => {
    useFakePollers();
    arrange({ status: { space_id: SPACE_ID, status: 'ERROR', error: 'The knowledge base could not be read.' } });
    renderPage();

    expect(await screen.findByText('The knowledge base could not be read.')).toBeInTheDocument();
    expect(screen.getByText(t('common.statusUnavailable'))).toBeInTheDocument();

    arrange();
    await userEvent.setup().click(screen.getByRole('button', { name: t('spaceDetail.retry') }));

    expect(await screen.findByRole('heading', { name: 'Payments Service' })).toBeInTheDocument();
  });
});
