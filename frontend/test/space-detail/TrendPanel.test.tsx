import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import i18n from '../../src/i18n';
import TrendPanel from '../../src/pages/space-detail/TrendPanel';

const apiMock = vi.hoisted(() => ({ getSpaceTrend: vi.fn() }));

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  api: apiMock,
}));

const t = (key: string) => i18n.t(key) as string;

async function openPanel() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <TrendPanel spaceId="alpha" />
    </QueryClientProvider>
  );
  expect(apiMock.getSpaceTrend).not.toHaveBeenCalled();
  await userEvent.setup().click(screen.getByRole('button', { name: t('spaceTrend.title') }));
}

beforeEach(() => {
  apiMock.getSpaceTrend.mockReset();
});

describe('TrendPanel', () => {
  it('lists the points with their total component count', async () => {
    apiMock.getSpaceTrend.mockResolvedValue([
      {
        time: '2026-03-01T10:00:00Z',
        run_kind: 'refresh',
        commit: 'abcdef0123456789',
        components_by_type: { function: 30, class: 12 },
        components_by_language: { python: 42 },
        files: 7,
        lines: 900,
        call_graph_entries: 55,
      },
    ]);
    await openPanel();

    expect(await screen.findByRole('cell', { name: 'abcdef0' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: '42' })).toBeInTheDocument();
    expect(screen.getByRole('cell', { name: t('spaceTrend.runKind.refresh') })).toBeInTheDocument();
    expect(apiMock.getSpaceTrend).toHaveBeenCalledWith('alpha');
  });

  it('says there is no history yet', async () => {
    apiMock.getSpaceTrend.mockResolvedValue([]);
    await openPanel();
    expect(await screen.findByText(t('spaceTrend.empty'))).toBeInTheDocument();
  });

  it('says when the history cannot be loaded', async () => {
    apiMock.getSpaceTrend.mockRejectedValue(new Error('down'));
    await openPanel();
    expect(await screen.findByText(t('spaceTrend.loadFailed'))).toBeInTheDocument();
  });
});
