import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../../src/api/client';
import i18n from '../../src/i18n';
import ModelSection from '../../src/pages/space-detail/settings/ModelSection';

const apiMock = vi.hoisted(() => ({
  getConfig: vi.fn(),
  getIgnorePatterns: vi.fn(),
  updateSpaceSettings: vi.fn(),
}));

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  api: apiMock,
}));

const t = (key: string, options?: Record<string, unknown>) => i18n.t(key, options) as string;

const loadStatus = vi.fn(async () => null);

function renderSection(modelId: string | null = null, lockedReason?: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <ModelSection spaceId="alpha" modelId={modelId} loadStatus={loadStatus} lockedReason={lockedReason} />
    </QueryClientProvider>
  );
}

const saveButton = () => screen.getByRole('button', { name: t('modelSelector.save') });
const select = () => createWrapper(document.body).findSelect()!;
const trigger = () => select().findTrigger().getElement();

async function pick(modelId: string) {
  const user = userEvent.setup();
  await screen.findByText(t('modelSelector.label'));
  await user.click(trigger());
  await user.click(screen.getByRole('option', { name: modelId }));
  return user;
}

beforeEach(() => {
  apiMock.getConfig.mockReset().mockResolvedValue({
    models: {
      allowed_models: ['model-a', 'model-b'],
      workloads: [{ workload: 'summarization', default_model: 'model-a' }],
    },
  });
  apiMock.getIgnorePatterns.mockReset().mockResolvedValue({ editable: true });
  apiMock.updateSpaceSettings.mockReset().mockResolvedValue({ model_id: 'model-b', effective_model_id: 'model-b' });
  loadStatus.mockClear();
});

describe('the model section of the space settings', () => {
  it('shows the deployment default, then saves the picked model', async () => {
    renderSection();
    expect(await screen.findByText(t('modelSelector.deploymentDefault', { model: 'model-a' }))).toBeInTheDocument();
    expect(saveButton()).toBeDisabled();

    const user = await pick('model-b');
    await user.click(saveButton());

    expect(apiMock.updateSpaceSettings).toHaveBeenCalledWith('alpha', { model_id: 'model-b' });
    expect(loadStatus).toHaveBeenCalled();
    expect(await screen.findByText(t('modelSelector.saved'))).toBeInTheDocument();
  });

  it('says the model is not allowed when the server refuses it', async () => {
    apiMock.updateSpaceSettings.mockRejectedValue(new ApiError(400, { detail: 'refused' }));
    renderSection();
    const user = await pick('model-b');
    await user.click(saveButton());

    expect(await screen.findByText(t('modelSelector.notAllowed'))).toBeInTheDocument();
  });

  it('flags a stored model that left the allowed list', async () => {
    renderSection('model-gone');
    expect(await screen.findByText(t('modelSelector.notAllowed'))).toBeInTheDocument();
    expect(screen.getByText('model-gone')).toBeInTheDocument();
  });

  it('is disabled for a user who cannot change the space', async () => {
    apiMock.getIgnorePatterns.mockResolvedValue({ editable: false });
    renderSection();

    expect(await screen.findByText(t('modelSelector.readOnly'))).toBeInTheDocument();
    expect(trigger()).toBeDisabled();
    expect(screen.queryByRole('button', { name: t('modelSelector.save') })).not.toBeInTheDocument();
  });

  it('cannot be saved while the space is locked', async () => {
    renderSection(null, 'Disabled while Refresh is running.');
    await pick('model-b');
    expect(saveButton()).toHaveAttribute('aria-disabled', 'true');
  });

  it('is absent when the deployment lists no models', async () => {
    apiMock.getConfig.mockResolvedValue({ models: { workloads: [] } });
    renderSection();
    await vi.waitFor(() => expect(apiMock.getConfig).toHaveBeenCalled());
    expect(screen.queryByText(t('modelSelector.label'))).not.toBeInTheDocument();
  });
});
