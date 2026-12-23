import { act, render, screen } from '@testing-library/react';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter, Route, Routes } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { DuplicateStatus } from '../src/pages/create-space/DuplicateStatus';
import { statusIndicator } from '../src/pages/hyperspace-detail/status';
import SpaceDetail from '../src/pages/SpaceDetail';
import SpaceList from '../src/pages/SpaceList';
import i18n from '../src/i18n';
import { SPACE_ID, appConfig, readyStatus, spaceDetail } from './fixtures/spaceDetail';

const apiMock = vi.hoisted(() => ({
  getStatus: vi.fn(),
  getSpace: vi.fn(),
  getConfig: vi.fn(),
  listSpaces: vi.fn(),
  listGitCredentials: vi.fn(),
  getGlobalMetrics: vi.fn(),
}));

vi.mock('../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../src/api/client')>()),
  api: apiMock,
}));

const POLL_INTERVAL_MS = 5000;

const t = (key: string) => i18n.t(key) as string;

function renderAt(path: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[path]}>
        <Routes>
          <Route path="/" element={<SpaceList />} />
          <Route path="/spaces/:spaceId" element={<SpaceDetail />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>
  );
}

async function advance(milliseconds: number) {
  await act(async () => {
    await vi.advanceTimersByTimeAsync(milliseconds);
  });
}

beforeEach(() => {
  vi.useFakeTimers();
  for (const mock of Object.values(apiMock)) mock.mockReset();
  apiMock.getConfig.mockResolvedValue(appConfig);
  apiMock.getSpace.mockResolvedValue(spaceDetail);
  apiMock.listGitCredentials.mockResolvedValue([]);
  apiMock.getStatus.mockResolvedValue({ ...readyStatus, status: 'STOPPED' });
});

afterEach(() => {
  vi.useRealTimers();
});

describe('a space whose refresh was stopped', () => {
  it('loads its snapshot, says it is stopped and stops polling', async () => {
    renderAt(`/spaces/${SPACE_ID}`);
    await advance(0);

    expect(apiMock.getSpace).toHaveBeenCalledWith(SPACE_ID);
    expect(screen.getByRole('tab', { name: t('spaceDetail.tabCodebase') })).toBeInTheDocument();
    // The header badge and the "stopped" alert.
    expect(screen.getAllByText(t('common.statusStopped'))).toHaveLength(2);
    expect(screen.queryByText(t('common.statusReady'))).not.toBeInTheDocument();

    await advance(POLL_INTERVAL_MS * 3);
    expect(apiMock.getStatus).toHaveBeenCalledTimes(1);
  });
});

describe('space list statuses', () => {
  it.each([
    ['STOPPED', 'common.statusStopped'],
    ['PENDING_UPLOAD', 'common.statusPendingUpload'],
    ['DELETING', 'common.statusDeleting'],
    ['UNKNOWN', 'common.statusUnavailable'],
  ])('names %s instead of loading forever', async (status, labelKey) => {
    apiMock.listSpaces.mockResolvedValue([{ space_id: 'alpha', status }]);
    renderAt('/');
    await advance(0);

    expect(screen.getByText(t(labelKey))).toBeInTheDocument();
    expect(screen.queryByText(t('common.statusLoading'))).not.toBeInTheDocument();
  });

  it('keeps polling while a space is being deleted and not once it is stopped', async () => {
    apiMock.listSpaces.mockResolvedValue([{ space_id: 'alpha', status: 'DELETING' }]);
    renderAt('/');
    await advance(0);
    apiMock.listSpaces.mockResolvedValue([{ space_id: 'alpha', status: 'STOPPED' }]);
    await advance(POLL_INTERVAL_MS);
    expect(apiMock.listSpaces).toHaveBeenCalledTimes(2);

    await advance(POLL_INTERVAL_MS * 3);
    expect(apiMock.listSpaces).toHaveBeenCalledTimes(2);
  });
});

describe('other status badges', () => {
  it('translates STOPPED in the duplicate list and the hyperspace member table', () => {
    render(
      <>
        <DuplicateStatus status="STOPPED" />
        {statusIndicator('STOPPED')}
      </>
    );

    expect(screen.getAllByText(t('common.statusStopped'))).toHaveLength(2);
    expect(screen.queryByText('STOPPED')).not.toBeInTheDocument();
  });
});
