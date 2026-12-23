import { act, render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { MemoryRouter } from 'react-router-dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { api, ApiError } from '../../src/api/client';
import i18n from '../../src/i18n';
import CreateSpace from '../../src/pages/CreateSpace';
import { TokenConsumptionTable } from '../../src/pages/space-detail/TokenConsumptionTable';
import { buildConfig, connectedCredentials, estimateResult, succeededEstimate } from '../fixtures/createSpace';

const t = (key: string, options?: Record<string, unknown>) => i18n.t(key, options) as string;

async function openEstimate() {
  const user = userEvent.setup();
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <CreateSpace />
      </MemoryRouter>
    </QueryClientProvider>
  );
  await act(async () => {});
  // Pasted, not typed: a keystroke re-renders the whole form, which a busy machine cannot do 35 times in time.
  await user.click(screen.getByPlaceholderText('https://github.com/org/repo.git'));
  await user.paste('https://github.com/acme/widgets.git');
  await user.click(screen.getByRole('button', { name: t('createSpace.continue') }));
  return user;
}

const confirmButton = () => screen.getByRole('button', { name: t('estimate.confirm') });
const dialog = () => screen.getByRole('dialog', { name: t('estimate.title') });
const isDialogOpen = () => !/awsui_hidden/.test(dialog().className);
const cancelInDialog = () =>
  Array.from(dialog().querySelectorAll('button')).find((button) => button.textContent === t('estimate.cancel'))!;

beforeEach(() => {
  vi.spyOn(api, 'getConfig').mockResolvedValue(buildConfig());
  vi.spyOn(api, 'listGitCredentials').mockResolvedValue(connectedCredentials);
  vi.spyOn(api, 'listSpaces').mockResolvedValue([]);
  vi.spyOn(api, 'getGitBranches').mockResolvedValue({ git_url: '', branches: [], tags: [] });
  vi.spyOn(api, 'createSpace').mockResolvedValue({ space_id: 'widgets' });
  vi.spyOn(api, 'startEstimate').mockResolvedValue({ estimate_id: 'estimate-1' });
  vi.spyOn(api, 'getEstimate').mockResolvedValue(succeededEstimate);
  vi.spyOn(api, 'cancelEstimate').mockResolvedValue(undefined);
});

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('the estimate step', () => {
  it('shows the figures and assumptions before anything is created', async () => {
    await openEstimate();

    expect(await screen.findByText('1.25 USD')).toBeInTheDocument();
    expect(screen.getByText('34,000')).toBeInTheDocument();
    expect(screen.getByText('One description per function.')).toBeInTheDocument();
    expect(screen.getByText(t('estimate.durationValue', { minutes: 1, seconds: 30 }))).toBeInTheDocument();
    expect(api.createSpace).not.toHaveBeenCalled();
  });

  it('cancels the estimate and creates nothing', async () => {
    const user = await openEstimate();
    await screen.findByText('1.25 USD');
    await user.click(cancelInDialog());

    expect(api.cancelEstimate).toHaveBeenCalledWith('estimate-1');
    expect(api.createSpace).not.toHaveBeenCalled();
    expect(isDialogOpen()).toBe(false);
  });

  it('cancels an estimate whose start answers after the user has left', async () => {
    let answer!: (value: { estimate_id: string }) => void;
    vi.mocked(api.startEstimate).mockReturnValue(new Promise((resolve) => (answer = resolve)));
    const user = await openEstimate();
    await user.click(cancelInDialog());
    await act(async () => answer({ estimate_id: 'late' }));

    expect(api.cancelEstimate).toHaveBeenCalledWith('late');
    expect(api.getEstimate).not.toHaveBeenCalled();
  });

  it('polls a running estimate until it has a result', async () => {
    vi.mocked(api.getEstimate)
      .mockResolvedValueOnce({ estimate_id: 'estimate-1', state: 'running', result: null, error: null })
      .mockResolvedValue(succeededEstimate);
    await openEstimate();

    expect(screen.getByText(t('estimate.running'))).toBeInTheDocument();
    expect(confirmButton()).toBeDisabled();
    // The second poll is a real two seconds away.
    await waitFor(() => expect(confirmButton()).toBeEnabled(), { timeout: 10000 });
    expect(api.getEstimate).toHaveBeenCalledTimes(2);
  }, 15000);

  it('shows the failed job and starts again on retry', async () => {
    vi.mocked(api.getEstimate).mockResolvedValue({
      estimate_id: 'estimate-1',
      state: 'failed',
      result: null,
      error: 'The repository could not be cloned.',
    });
    const user = await openEstimate();

    expect(
      await screen.findByText(t('estimate.failed', { error: 'The repository could not be cloned.' }))
    ).toBeInTheDocument();
    expect(confirmButton()).toBeDisabled();
    await user.click(screen.getByRole('button', { name: t('estimate.retry') }));
    expect(api.startEstimate).toHaveBeenCalledTimes(2);
  });

  it('says the server is busy on a 429', async () => {
    vi.mocked(api.startEstimate).mockRejectedValue(new ApiError(429, { detail: 'full' }));
    await openEstimate();
    expect(await screen.findByText(t('estimate.busy'))).toBeInTheDocument();
  });

  it('says when no prices are configured', async () => {
    vi.mocked(api.getEstimate).mockResolvedValue({
      ...succeededEstimate,
      result: { ...estimateResult, estimated_cost: null, currency: null },
    });
    await openEstimate();
    expect(await screen.findByText(t('estimate.costNotConfigured'))).toBeInTheDocument();
  });

  it('has no raw keys in Japanese', async () => {
    await i18n.changeLanguage('ja');
    await openEstimate();
    await screen.findByText('1.25 USD');
    expect(dialog().textContent).not.toMatch(/estimate\./);
  });
});

describe('the estimate beside the real usage', () => {
  it('is a row above the creation rows and is not added to the totals', () => {
    render(
      <TokenConsumptionTable
        usage={{
          space_creation: {
            generated_at: '2026-03-01T10:05:00Z',
            by_model: { 'model-a': { input: 100, output: 10 } },
            totals: { input: 100, output: 10, total: 110 },
          },
        }}
        estimate={{ estimate_id: 'estimate-1', created_at: '2026-03-01T10:00:00Z', result: estimateResult }}
      />
    );

    const rows = screen.getAllByRole('row').slice(1);
    expect(rows[0]).toHaveTextContent(`${t('estimate.rowLabel')} (1.25 USD)`);
    expect(rows[0]).toHaveTextContent('39,600');
    expect(rows[1]).toHaveTextContent(t('spaceDetail.tokenOp.space_creation'));
    expect(screen.getByText(t('components.totalsText', { input: '100', output: '10', thinking: '', total: '110' }))).toBeInTheDocument();
  });
});
