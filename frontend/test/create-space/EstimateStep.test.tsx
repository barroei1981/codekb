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

function renderCreateSpace() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter>
        <CreateSpace />
      </MemoryRouter>
    </QueryClientProvider>
  );
}

async function openEstimate() {
  const user = userEvent.setup();
  renderCreateSpace();
  await act(async () => {});
  // Pasted, not typed: a keystroke re-renders the whole form, which a busy machine cannot do 35 times in time.
  await user.click(screen.getByPlaceholderText('https://github.com/org/repo.git'));
  await user.paste('https://github.com/acme/widgets.git');
  await user.click(screen.getByRole('button', { name: t('createSpace.continue') }));
  return user;
}

async function openUploadEstimate() {
  const user = userEvent.setup();
  renderCreateSpace();
  await act(async () => {});
  await user.click(screen.getByRole('radio', { name: /Upload zip/ }));
  await user.click(screen.getByPlaceholderText('my-service'));
  await user.paste('billing');
  await user.upload(document.querySelector<HTMLInputElement>('input[type="file"]')!, new File(['zip'], 'billing.zip'));
  await user.click(screen.getByRole('button', { name: t('createSpace.continue') }));
  return user;
}

const warning = () => screen.findByText(t('estimate.unavailable'));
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
    expect(confirmButton()).toBeEnabled();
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

describe('creating without an estimate', () => {
  beforeEach(() => {
    vi.spyOn(api, 'getEstimateUploadUrl').mockResolvedValue({
      estimate_id: 'estimate-1',
      upload_url: 'https://s3.example.com/estimate',
      expires_in: 3600,
    });
    vi.spyOn(api, 'getUploadUrl').mockResolvedValue({
      space_id: 'upload-1',
      upload_url: 'https://s3.example.com/space',
      s3_key: 'uploads/upload-1.zip',
      expires_in: 3600,
    });
    vi.spyOn(api, 'uploadZipToS3').mockResolvedValue(undefined);
    vi.spyOn(api, 'startUploadAnalysis').mockResolvedValue({});
  });

  const failedJob = { estimate_id: 'estimate-1', state: 'failed' as const, result: null, error: 'No disk.' };

  it.each([
    ['the estimate request', () => vi.mocked(api.startEstimate).mockRejectedValue(new Error('No disk.'))],
    ['the polling', () => vi.mocked(api.getEstimate).mockRejectedValue(new Error('No disk.'))],
    ['the estimate job', () => vi.mocked(api.getEstimate).mockResolvedValue(failedJob)],
  ])('warns with the reason and waits for confirmation when %s fails', async (_stage, breakIt) => {
    breakIt();
    const user = await openEstimate();

    expect(await warning()).toBeInTheDocument();
    expect(screen.getByText(t('estimate.failed', { error: 'No disk.' }))).toBeInTheDocument();
    expect(screen.getByText(t('estimate.createWithout'))).toBeInTheDocument();
    expect(api.createSpace).not.toHaveBeenCalled();
    await user.click(confirmButton());

    expect(api.createSpace).toHaveBeenCalledWith(expect.objectContaining({ estimate_id: undefined }));
  });

  it('lets a busy server be skipped', async () => {
    vi.mocked(api.startEstimate).mockRejectedValue(new ApiError(429, { detail: 'full' }));
    const user = await openEstimate();
    await warning();
    await user.click(confirmButton());

    expect(api.createSpace).toHaveBeenCalledTimes(1);
  });

  it('keeps the refusal of the Git host visible, from the estimate and from the creation', async () => {
    const refusal = new ApiError(400, { detail: "Host is not in the allowed Git hosts list." });
    vi.mocked(api.startEstimate).mockRejectedValue(refusal);
    vi.mocked(api.createSpace).mockRejectedValue(refusal);
    const user = await openEstimate();
    await warning();
    expect(dialog().textContent).toContain(t('createSpace.errHostNotPermitted'));
    await user.click(confirmButton());

    const flashed = `${t('createSpace.failedToStart')} ${t('createSpace.errHostNotPermitted')}`;
    expect(await screen.findByText(flashed, { exact: false })).toBeInTheDocument();
    expect(isDialogOpen()).toBe(false);
  });

  it.each([
    ['the upload URL', () => vi.mocked(api.getEstimateUploadUrl).mockRejectedValue(new Error('No disk.'))],
    ['the upload', () => vi.mocked(api.uploadZipToS3).mockRejectedValueOnce(new Error('No disk.'))],
    ['the estimate request', () => vi.mocked(api.startEstimate).mockRejectedValue(new Error('No disk.'))],
    ['the estimate job', () => vi.mocked(api.getEstimate).mockResolvedValue(failedJob)],
  ])('sends the zip to the space itself when %s of an upload fails', async (_stage, breakIt) => {
    breakIt();
    const user = await openUploadEstimate();
    expect(await warning()).toBeInTheDocument();
    expect(screen.getByText(t('estimate.failed', { error: 'No disk.' }))).toBeInTheDocument();
    expect(api.getUploadUrl).not.toHaveBeenCalled();
    await user.click(confirmButton());

    expect(api.uploadZipToS3).toHaveBeenLastCalledWith('https://s3.example.com/space', expect.any(File));
    expect(api.startUploadAnalysis).toHaveBeenCalledWith(
      expect.objectContaining({ space_id: 'upload-1', estimate_id: undefined })
    );
  });

  it('shows why an upload could not be created without an estimate', async () => {
    vi.mocked(api.getEstimateUploadUrl).mockRejectedValue(new Error('No disk.'));
    vi.mocked(api.getUploadUrl).mockRejectedValue(new Error('Uploads are refused.'));
    const user = await openUploadEstimate();
    await warning();
    await user.click(confirmButton());

    expect(
      await screen.findByText(`${t('createSpace.failedToUpload')} Uploads are refused.`)
    ).toBeInTheDocument();
  });

  it('estimates again on retry after a failed upload', async () => {
    vi.mocked(api.uploadZipToS3).mockRejectedValueOnce(new Error('No disk.'));
    const user = await openUploadEstimate();
    await warning();
    await user.click(screen.getByRole('button', { name: t('estimate.retry') }));

    expect(await screen.findByText('1.25 USD')).toBeInTheDocument();
  });

  it.each(['ja', 'ko'])('has no raw keys in %s', async (language) => {
    await i18n.changeLanguage(language);
    vi.mocked(api.startEstimate).mockRejectedValue(new Error('No disk.'));
    await openEstimate();

    expect(await warning()).toBeInTheDocument();
    expect(t('estimate.unavailable')).not.toBe(i18n.getFixedT('en')('estimate.unavailable'));
    expect(dialog().textContent).not.toMatch(/estimate\./);
  });
});
