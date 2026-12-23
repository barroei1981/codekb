import { act, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import App from '../src/App';
import { ApiError } from '../src/api/client';
import i18n from '../src/i18n';

const apiMock = vi.hoisted(() => ({ getConfig: vi.fn(), listAudit: vi.fn(), getGitBranches: vi.fn() }));

vi.mock('../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../src/api/client')>()),
  api: apiMock,
}));

const t = (key: string) => i18n.t(key) as string;

const entry = (entryId: string, time: string, spaceId: string) => ({
  schema_version: 1,
  entry_id: entryId,
  time,
  actor: { subject: 'sub-1', auth_mode: 'cognito' },
  action: 'space.delete',
  object: { type: 'space', id: spaceId },
  outcome: 'succeeded' as const,
  detail: null,
  request_id: null,
});

async function openApp(path: string) {
  window.history.pushState({}, '', path);
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  render(
    <QueryClientProvider client={queryClient}>
      <App />
    </QueryClientProvider>
  );
  await act(async () => {});
  return userEvent.setup();
}

const auditLink = () => screen.queryByRole('link', { name: t('nav.audit') });
const bodyRows = () => screen.getAllByRole('row').slice(1).map((row) => row.textContent);

beforeEach(() => {
  apiMock.getConfig.mockReset().mockResolvedValue({ permissions: ['audit:read'] });
  apiMock.listAudit.mockReset().mockResolvedValue({
    entries: [entry('b', '2026-03-02T10:00:00Z', 'newer'), entry('a', '2026-03-01T10:00:00Z', 'older')],
    next_cursor: null,
  });
});

afterEach(() => {
  window.history.pushState({}, '', '/');
});

describe('the audit page', () => {
  it('is linked from the navigation only for a holder of audit:read', async () => {
    apiMock.getConfig.mockResolvedValue({ permissions: [] });
    await openApp('/audit');
    expect(auditLink()).not.toBeInTheDocument();
  });

  it('shows the entries in the order the server gives them, newest first', async () => {
    await openApp('/audit');

    expect(auditLink()).toHaveAttribute('href', '/audit');
    await waitFor(() => expect(bodyRows()).toHaveLength(2));
    expect(bodyRows()[0]).toContain('space newer');
    expect(bodyRows()[1]).toContain('space older');
    expect(screen.getAllByText(t('audit.outcome.succeeded'))).toHaveLength(2);
  });

  it('passes the filters to the server', async () => {
    const user = await openApp('/audit');
    const [spaceInput, userInput] = createWrapper(document.body).findAllInputs();
    await user.type(spaceInput.findNativeInput().getElement(), 'billing');
    await user.type(userInput.findNativeInput().getElement(), 'sub-9');
    const actions = createWrapper(document.body).findSelect()!;
    await user.click(actions.findTrigger().getElement());
    await user.click(screen.getByRole('option', { name: 'space.delete' }));
    const [fromPicker] = createWrapper(document.body).findAllDatePickers();
    await user.type(fromPicker.findNativeInput().getElement(), '2026/03/01');
    await user.tab();
    await user.click(screen.getByRole('button', { name: t('audit.apply') }));

    expect(apiMock.listAudit).toHaveBeenLastCalledWith(
      expect.objectContaining({
        space: 'billing',
        user: 'sub-9',
        action: 'space.delete',
        from: '2026-03-01T00:00:00Z',
        to: '',
      })
    );
  });

  it('loads the next page from the cursor', async () => {
    apiMock.listAudit
      .mockResolvedValueOnce({ entries: [entry('b', '2026-03-02T10:00:00Z', 'newer')], next_cursor: 'cursor-2' })
      .mockResolvedValue({ entries: [entry('a', '2026-03-01T10:00:00Z', 'older')], next_cursor: null });
    const user = await openApp('/audit');
    await user.click(await screen.findByRole('button', { name: t('audit.loadMore') }));

    await waitFor(() => expect(bodyRows()).toHaveLength(2));
    expect(apiMock.listAudit).toHaveBeenLastCalledWith({ cursor: 'cursor-2' });
    expect(screen.queryByRole('button', { name: t('audit.loadMore') })).not.toBeInTheDocument();
  });

  it('refuses a user without the permission', async () => {
    apiMock.getConfig.mockResolvedValue({ permissions: [] });
    apiMock.listAudit.mockRejectedValue(new ApiError(403, { error: 'permission_denied', message: 'no' }));
    await openApp('/audit');

    expect(await screen.findByText(t('audit.accessDenied'))).toBeInTheDocument();
    expect(screen.queryByRole('table')).not.toBeInTheDocument();
  });

  it('shows why the log could not be loaded', async () => {
    apiMock.listAudit.mockRejectedValue(new ApiError(422, { detail: 'The time range may not exceed 31 days.' }));
    await openApp('/audit');

    const alert = (await screen.findByText(t('audit.loadError'))).closest('div')!.parentElement!.parentElement!;
    expect(within(alert).getByText('The time range may not exceed 31 days.')).toBeInTheDocument();
  });
});
