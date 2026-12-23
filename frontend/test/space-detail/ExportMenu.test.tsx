import { render, screen, waitFor } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../../src/api/client';
import i18n from '../../src/i18n';
import ExportMenu from '../../src/pages/space-detail/ExportMenu';

const apiMock = vi.hoisted(() => ({ exportSpace: vi.fn() }));

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  api: apiMock,
}));

const t = (key: string) => i18n.t(key) as string;
const showError = vi.fn();
const savedFiles: string[] = [];

async function choose(itemKey: string) {
  const user = userEvent.setup();
  await user.click(screen.getByRole('button', { name: t('spaceExport.button') }));
  await user.click(screen.getByRole('menuitem', { name: t(itemKey) }));
}

beforeEach(() => {
  apiMock.exportSpace.mockReset().mockResolvedValue(new Blob(['content']));
  showError.mockReset();
  savedFiles.length = 0;
  URL.createObjectURL = vi.fn(() => 'blob:export');
  URL.revokeObjectURL = vi.fn();
  vi.spyOn(HTMLAnchorElement.prototype, 'click').mockImplementation(function (this: HTMLAnchorElement) {
    savedFiles.push(this.download);
  });
});

describe('ExportMenu', () => {
  it.each([
    ['spaceExport.json', 'json'],
    ['spaceExport.markdown', 'md'],
  ])('downloads the space for %s', async (itemKey, format) => {
    render(<ExportMenu spaceId="alpha" showError={showError} />);
    await choose(itemKey);

    expect(apiMock.exportSpace).toHaveBeenCalledWith('alpha', format);
    await waitFor(() => expect(savedFiles).toEqual([`alpha.codekb.${format}`]));
    expect(URL.revokeObjectURL).toHaveBeenCalledWith('blob:export');
  });

  it.each([
    [new Error('down'), 'spaceExport.failed'],
    [new ApiError(409, { detail: 'not ready' }), 'spaceExport.notReady'],
  ])('says why nothing was downloaded', async (error, messageKey) => {
    apiMock.exportSpace.mockRejectedValue(error);
    render(<ExportMenu spaceId="alpha" showError={showError} />);
    await choose('spaceExport.json');

    await waitFor(() => expect(showError).toHaveBeenCalledWith(t(messageKey)));
    expect(savedFiles).toEqual([]);
  });
});
