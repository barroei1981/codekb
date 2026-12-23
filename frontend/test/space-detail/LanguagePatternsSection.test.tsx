import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../../src/api/client';
import i18n from '../../src/i18n';
import LanguagePatternsSection from '../../src/pages/space-detail/settings/LanguagePatternsSection';

const apiMock = vi.hoisted(() => ({
  getLanguagePatterns: vi.fn(),
  putLanguagePatterns: vi.fn(),
}));

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  api: apiMock,
}));

const t = (key: string, options?: Record<string, unknown>) => i18n.t(key, options) as string;
const key = (name: string) => t(`spaceSettings.languagePatterns.${name}`);

const patterns = {
  deployment: [{ pattern: 'JCL.SRC/*', language: 'jcl' }],
  space: [{ pattern: 'COBOL.SRC/*', language: 'cobol' }],
  languages: ['cobol', 'jcl', 'rexx'],
  editable: true,
};

function renderSection(lockedReason?: string) {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  return render(
    <QueryClientProvider client={queryClient}>
      <LanguagePatternsSection spaceId="alpha" lockedReason={lockedReason} />
    </QueryClientProvider>
  );
}

const saveButton = () => screen.getByRole('button', { name: key('save') });

beforeEach(async () => {
  await i18n.changeLanguage('en');
  apiMock.getLanguagePatterns.mockReset().mockResolvedValue(patterns);
  apiMock.putLanguagePatterns
    .mockReset()
    .mockImplementation((_id: string, space: unknown) => Promise.resolve({ space }));
});

describe('the language patterns section', () => {
  it('lists the deployment patterns and saves the edited rows', async () => {
    renderSection();
    const user = userEvent.setup();
    const pattern = await screen.findByRole('textbox');
    await user.clear(pattern);
    await user.type(pattern, 'SRC/*');
    await user.click(screen.getByRole('button', { name: key('add') }));
    await user.type(screen.getAllByRole('textbox')[1], 'PROC/*');
    await user.click(saveButton());

    expect(screen.getByText('JCL.SRC/*')).toBeInTheDocument();
    expect(apiMock.putLanguagePatterns).toHaveBeenCalledWith('alpha', [
      { pattern: 'SRC/*', language: 'cobol' },
      { pattern: 'PROC/*', language: 'cobol' },
    ]);
    expect(await screen.findByText(key('saved'))).toBeInTheDocument();
  });

  it('removes a row', async () => {
    renderSection();
    const user = userEvent.setup();
    await screen.findByRole('textbox');
    await user.click(screen.getByRole('button', { name: key('remove') }));
    await user.click(saveButton());

    expect(apiMock.putLanguagePatterns).toHaveBeenCalledWith('alpha', []);
  });

  it('shows a localized message for each invalid entry and keeps the rows', async () => {
    apiMock.putLanguagePatterns.mockRejectedValue(
      new ApiError(422, {
        detail: 'Some language patterns are invalid; nothing was saved.',
        invalid_entries: [{ index: 0, reason: 'negation_not_allowed' }],
      })
    );
    renderSection();
    const user = userEvent.setup();
    await screen.findByRole('textbox');
    await user.click(saveButton());

    expect(
      await screen.findByText(t('spaceSettings.languagePatterns.invalid.negation_not_allowed', { index: 1 }))
    ).toBeInTheDocument();
    expect(screen.getByRole('textbox')).toHaveValue('COBOL.SRC/*');
  });

  it('is read-only for a caller who may not change the space', async () => {
    apiMock.getLanguagePatterns.mockResolvedValue({ ...patterns, editable: false });
    renderSection();

    expect(await screen.findByText(key('readOnly'))).toBeInTheDocument();
    expect(screen.getByText('COBOL.SRC/*')).toBeInTheDocument();
    expect(screen.queryByRole('textbox')).not.toBeInTheDocument();
  });

  it.each(['ja', 'ko'])('shows no raw keys in %s', async (language) => {
    await i18n.changeLanguage(language);
    renderSection();
    await screen.findByRole('textbox');

    expect(document.body.textContent).not.toContain('spaceSettings.');
    await i18n.changeLanguage('en');
  });
});
