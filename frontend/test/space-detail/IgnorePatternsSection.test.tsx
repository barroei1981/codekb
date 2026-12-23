import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../../src/api/client';
import i18n from '../../src/i18n';
import IgnorePatternsSection from '../../src/pages/space-detail/settings/IgnorePatternsSection';
import SpaceSettingsPanel from '../../src/pages/space-detail/settings/SpaceSettingsPanel';

const apiMock = vi.hoisted(() => ({
  getIgnorePatterns: vi.fn(),
  putIgnorePatterns: vi.fn(),
  getConfig: vi.fn(async () => ({})),
}));

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  api: apiMock,
}));

const t = (key: string, options?: Record<string, unknown>) => i18n.t(key, options) as string;

const patterns = {
  deployment: ['node_modules/'],
  repository: ['docs/'],
  space: ['vendor/'],
  editable: true,
  applies_from: 'next_refresh' as const,
};

function renderWithQueries(element: React.ReactElement) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(<QueryClientProvider client={queryClient}>{element}</QueryClientProvider>);
}

const textbox = () => screen.findByRole('textbox');
const saveButton = () => screen.getByRole('button', { name: t('spaceSettings.ignore.save') });

async function replaceText(value: string) {
  const user = userEvent.setup();
  await user.clear(await textbox());
  await user.type(await textbox(), value);
  await user.click(saveButton());
  return user;
}

beforeEach(() => {
  apiMock.getIgnorePatterns.mockReset().mockResolvedValue(patterns);
  apiMock.putIgnorePatterns.mockReset().mockImplementation((_id: string, space: string[]) =>
    Promise.resolve({ ...patterns, space })
  );
});

describe('the space settings panel', () => {
  it('loads the patterns only when it is opened', async () => {
    renderWithQueries(<SpaceSettingsPanel spaceId="alpha" modelId={null} loadStatus={async () => null} />);
    expect(apiMock.getIgnorePatterns).not.toHaveBeenCalled();

    await userEvent.setup().click(screen.getByRole('button', { name: t('spaceSettings.title') }));

    expect(await textbox()).toHaveValue('vendor/');
    expect(apiMock.getIgnorePatterns).toHaveBeenCalledWith('alpha');
  });
});

describe('the ignore patterns section', () => {
  it('lists the three sources and saves the space lines split by line', async () => {
    renderWithQueries(<IgnorePatternsSection spaceId="alpha" />);
    await replaceText('dist/\n!dist/keep.py\n');

    expect(screen.getByText('node_modules/')).toBeInTheDocument();
    expect(screen.getByText('docs/')).toBeInTheDocument();
    expect(apiMock.putIgnorePatterns).toHaveBeenCalledWith('alpha', ['dist/', '!dist/keep.py']);
    expect(await screen.findByText(t('spaceSettings.ignore.saved'))).toBeInTheDocument();
  });

  it('names each invalid line and keeps what was typed', async () => {
    apiMock.putIgnorePatterns.mockRejectedValue(
      new ApiError(422, {
        detail: 'Invalid ignore patterns',
        invalid_lines: [{ line: 2, reason: "'..' is not allowed" }],
      })
    );
    renderWithQueries(<IgnorePatternsSection spaceId="alpha" />);
    await replaceText('ok/\n../up');

    expect(
      await screen.findByText(t('spaceSettings.ignore.invalidLine', { line: 2, reason: "'..' is not allowed" }))
    ).toBeInTheDocument();
    expect(await textbox()).toHaveValue('ok/\n../up');
    expect(screen.queryByText(t('spaceSettings.ignore.saved'))).not.toBeInTheDocument();
  });

  it('sends nothing when a line is longer than the server takes', async () => {
    renderWithQueries(<IgnorePatternsSection spaceId="alpha" />);
    const user = userEvent.setup();
    await user.clear(await textbox());
    await user.click(await textbox());
    await user.paste('a'.repeat(513));
    await user.click(saveButton());

    expect(screen.getByText(t('spaceSettings.ignore.tooLong', { patterns: 200, characters: 512 }))).toBeInTheDocument();
    expect(apiMock.putIgnorePatterns).not.toHaveBeenCalled();
  });

  it('explains a save refused because the space is busy', async () => {
    apiMock.putIgnorePatterns.mockRejectedValue(
      new ApiError(409, { detail: 'busy', reason: 'space_busy', operation: 'refresh' })
    );
    renderWithQueries(<IgnorePatternsSection spaceId="alpha" />);
    await replaceText('dist/');

    expect(await screen.findByText(t('spaceLock.disabledReason', { operation: 'Refresh' }))).toBeInTheDocument();
  });

  it('cannot be saved while the space is locked', async () => {
    renderWithQueries(<IgnorePatternsSection spaceId="alpha" lockedReason="Disabled while Refresh is running." />);
    await textbox();
    expect(saveButton()).toHaveAttribute('aria-disabled', 'true');
  });

  it('is read-only for a user who cannot change the space', async () => {
    apiMock.getIgnorePatterns.mockResolvedValue({ ...patterns, editable: false });
    renderWithQueries(<IgnorePatternsSection spaceId="alpha" />);

    expect(await screen.findByText(t('spaceSettings.ignore.readOnly'))).toBeInTheDocument();
    expect(screen.getByText('vendor/')).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
    expect(screen.queryByRole('button', { name: t('spaceSettings.ignore.save') })).not.toBeInTheDocument();
  });

  it('says so when the patterns cannot be loaded', async () => {
    apiMock.getIgnorePatterns.mockRejectedValue(new Error('down'));
    renderWithQueries(<IgnorePatternsSection spaceId="alpha" />);
    await waitFor(() => expect(screen.getByText(t('spaceSettings.ignore.loadFailed'))).toBeInTheDocument());
  });
});
