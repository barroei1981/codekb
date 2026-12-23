import { act, render, screen, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError, type AnalysisStatus } from '../src/api/client';
import i18n from '../src/i18n';
import SpaceDetail from '../src/pages/SpaceDetail';
import {
  SPACE_ID,
  analyzingStatus,
  appConfig,
  componentList,
  failedStatus,
  readyStatus,
  refreshingStatus,
  spaceDetail,
} from './fixtures/spaceDetail';

const apiMock = vi.hoisted(() => ({
  getStatus: vi.fn(),
  getSpace: vi.fn(),
  getConfig: vi.fn(),
  listComponents: vi.fn(),
  refreshSpace: vi.fn(),
  stopRun: vi.fn(),
}));

vi.mock('../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../src/api/client')>()),
  api: apiMock,
}));

const POLL_INTERVAL_MS = 5000;
const SINCE = '2026-03-01T10:00:00Z';

const t = (key: string, options?: Record<string, unknown>) => i18n.t(key, options) as string;

const locked = (status: AnalysisStatus, operation: string): AnalysisStatus => ({
  ...status,
  can_change: true,
  lock: { operation, since: SINCE },
});

async function advance(milliseconds: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(milliseconds);
  });
}

async function renderPage(status: AnalysisStatus) {
  apiMock.getStatus.mockResolvedValue(status);
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/spaces/${SPACE_ID}`]}>
        <Routes>
          <Route path="/spaces/:spaceId" element={<SpaceDetail />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
  await advance(0);
}

const user = () => userEvent.setup();
const stopButton = () => screen.queryByRole('button', { name: t('spaceRun.stop') });
const headerButton = (key: string) => screen.getAllByRole('button', { name: t(key) })[0];

async function confirmStop() {
  const actor = user();
  await actor.click(stopButton()!);
  await actor.click(screen.getByRole('button', { name: t('spaceRun.stopConfirm'), hidden: true }));
  await advance(0);
}

beforeEach(() => {
  vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
  Element.prototype.scrollIntoView = vi.fn();
  for (const mock of Object.values(apiMock)) mock.mockReset();
  apiMock.getConfig.mockResolvedValue(appConfig);
  apiMock.getSpace.mockResolvedValue(spaceDetail);
  apiMock.listComponents.mockResolvedValue(componentList);
  apiMock.stopRun.mockResolvedValue({ stopping: true, operation: 'refresh' });
});

afterEach(async () => {
  vi.useRealTimers();
  await i18n.changeLanguage('en');
});

describe('a busy space', () => {
  it('names the operation, disables the change actions and enables them on release', async () => {
    await renderPage(locked(readyStatus, 'settings'));

    expect(screen.getByText(t('spaceLock.busyHeader'))).toBeInTheDocument();
    expect(screen.getByText(/Settings change has been running since/)).toBeInTheDocument();
    expect(headerButton('spaceDetail.refreshSpace')).toHaveAttribute('aria-disabled', 'true');
    expect(headerButton('spaceDetail.delete')).toHaveAttribute('aria-disabled', 'true');
    expect(stopButton()).not.toBeInTheDocument();

    apiMock.getStatus.mockResolvedValue(readyStatus);
    await advance(POLL_INTERVAL_MS);

    expect(screen.queryByText(t('spaceLock.busyHeader'))).not.toBeInTheDocument();
    expect(headerButton('spaceDetail.refreshSpace')).toBeEnabled();
    expect(headerButton('spaceDetail.refreshSpace')).not.toHaveAttribute('aria-disabled');
  });

  it('names the holder when a refresh is refused as space_busy', async () => {
    await renderPage(readyStatus);
    apiMock.refreshSpace.mockRejectedValue(
      new ApiError(409, { detail: 'Space is busy', reason: 'space_busy', operation: 'delete', since: SINCE })
    );

    await user().click(headerButton('spaceDetail.refreshSpace'));
    await advance(0);

    expect(screen.getByText(t('spaceLock.disabledReason', { operation: 'Deletion' }))).toBeInTheDocument();
  });
});

describe('stopping a run', () => {
  it('stops a running refresh after confirmation and then shows it stopped', async () => {
    await renderPage(locked(refreshingStatus, 'refresh'));
    await confirmStop();

    expect(apiMock.stopRun).toHaveBeenCalledWith(SPACE_ID);
    expect(screen.getByRole('button', { name: t('spaceRun.stopping') })).toBeInTheDocument();

    apiMock.getStatus.mockResolvedValue({ ...readyStatus, status: 'STOPPED' });
    await advance(POLL_INTERVAL_MS);

    expect(screen.getByText(t('spaceRun.stoppedBody'))).toBeInTheDocument();
    expect(screen.queryByText(t('spaceLock.busyHeader'))).not.toBeInTheDocument();
  });

  it('offers the stop during a first analysis', async () => {
    await renderPage(locked(analyzingStatus, 'analysis'));
    expect(stopButton()).toBeInTheDocument();
  });

  it('offers no stop to a user without change rights', async () => {
    await renderPage({ ...locked(analyzingStatus, 'analysis'), can_change: false });
    expect(screen.getByText(t('spaceLock.busyHeader'))).toBeInTheDocument();
    expect(stopButton()).not.toBeInTheDocument();
  });

  it.each([undefined, null])('offers no stop when change rights are %s', async (canChange) => {
    await renderPage({ ...locked(analyzingStatus, 'analysis'), can_change: canChange });
    expect(screen.getByText(t('spaceLock.busyHeader'))).toBeInTheDocument();
    expect(stopButton()).not.toBeInTheDocument();
  });

  it('says so when nothing was running any more', async () => {
    apiMock.stopRun.mockResolvedValue({ stopping: false, reason: 'nothing_to_stop' });
    await renderPage(locked(analyzingStatus, 'analysis'));
    await confirmStop();

    expect(screen.getByText(t('spaceRun.nothingToStop'))).toBeInTheDocument();
    expect(apiMock.getStatus).toHaveBeenCalledTimes(2);
  });

  it('reports a failed stop request', async () => {
    apiMock.stopRun.mockRejectedValue(new ApiError(503, { detail: 'lock store down' }));
    await renderPage(locked(analyzingStatus, 'analysis'));
    await confirmStop();

    expect(screen.getByText(t('spaceRun.errStopFailed', { message: 'lock store down' }))).toBeInTheDocument();
    expect(stopButton()).toBeEnabled();
  });

  it.each(['ja', 'ko'])('shows the busy and stopped texts in %s', async (language) => {
    await i18n.changeLanguage(language);
    await renderPage({ ...failedStatus, stop_reason: 'stopped' });

    const body = t('spaceRun.analysisStoppedBody');
    expect(body).not.toBe(i18n.getFixedT('en')('spaceRun.analysisStoppedBody'));
    expect(screen.getByText(body)).toBeInTheDocument();
    expect(within(screen.getByRole('heading', { level: 1 }).closest('div')!.parentElement!.parentElement!).getByText(t('common.statusStopped'))).toBeInTheDocument();
  });
});

describe('a first analysis interrupted by a restart', () => {
  it('says it resumes, with no error and no delete prompt, and keeps polling', async () => {
    await renderPage({ ...failedStatus, resume_pending: true, failure_reason: 'shutdown' });

    expect(screen.getByText(t('spaceDetail.resumePending'))).toBeInTheDocument();
    expect(screen.queryByText(failedStatus.error!)).not.toBeInTheDocument();
    for (const button of screen.queryAllByRole('button', { name: t('spaceDetail.delete') })) {
      expect(button.closest('[role="dialog"]')).not.toBeNull();
    }

    apiMock.getStatus.mockResolvedValue({ ...analyzingStatus, resumed: true });
    await advance(POLL_INTERVAL_MS);

    expect(screen.getByText(t('spaceDetail.resumedNote'))).toBeInTheDocument();
  });

  it('explains that the source can no longer be restored', async () => {
    await renderPage({ ...failedStatus, failure_reason: 'resume_source_unavailable' });
    expect(screen.getByText(t('spaceDetail.resumeSourceUnavailable'))).toBeInTheDocument();
  });

  it('notes a resumed refresh', async () => {
    await renderPage({ ...refreshingStatus, resumed: true });
    expect(screen.getByText(t('spaceDetail.resumedNote'))).toBeInTheDocument();
  });
});

describe('the status as the server sends it', () => {
  // The response model writes every run field, null where nothing applies.
  const served = (status: AnalysisStatus, fields: Partial<AnalysisStatus> = {}): AnalysisStatus => ({
    ...status,
    lock: null,
    stop_reason: null,
    failure_reason: null,
    resume_pending: null,
    resumed: null,
    can_change: true,
    ...fields,
  });
  const since = { since: SINCE };

  it('offers the stop to a writer and hides it from a reader', async () => {
    await renderPage(served(analyzingStatus, { lock: { operation: 'analysis', ...since } }));
    expect(stopButton()).toBeInTheDocument();
    expect(screen.queryByText(t('spaceDetail.resumedNote'))).not.toBeInTheDocument();

    apiMock.getStatus.mockResolvedValue(
      served(analyzingStatus, { lock: { operation: 'analysis', ...since }, can_change: false })
    );
    await advance(POLL_INTERVAL_MS);

    expect(screen.getByText(t('spaceLock.busyHeader'))).toBeInTheDocument();
    expect(stopButton()).not.toBeInTheDocument();
  });

  it('shows a pending resume, then the resumed run', async () => {
    await renderPage(served(failedStatus, { resume_pending: true, failure_reason: 'shutdown' }));
    expect(screen.getByText(t('spaceDetail.resumePending'))).toBeInTheDocument();

    apiMock.getStatus.mockResolvedValue(served(analyzingStatus, { resumed: true }));
    await advance(POLL_INTERVAL_MS);

    expect(screen.getByText(t('spaceDetail.resumedNote'))).toBeInTheDocument();
  });

  it('shows the stopped text of a stopped first analysis', async () => {
    await renderPage(served(failedStatus, { stop_reason: 'stopped', failure_reason: 'stopped' }));
    expect(screen.getByText(t('spaceRun.analysisStoppedBody'))).toBeInTheDocument();
    expect(screen.queryByText(failedStatus.error!)).not.toBeInTheDocument();
  });
});
