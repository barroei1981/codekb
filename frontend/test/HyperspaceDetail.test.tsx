import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import { prettyDOM, render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { MemoryRouter, Route, Routes, useLocation } from 'react-router-dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../src/api/client';
import en from '../src/locales/en.json';
import HyperspaceDetail from '../src/pages/HyperspaceDetail';
import {
  HYPERSPACE_ID,
  invalidHyperspace,
  manySpaces,
  overviewCurrentHyperspace,
  overviewDocContents,
  overviewEnsuringHyperspace,
  overviewFailedHyperspace,
  overviewFailedWithoutMessageHyperspace,
  overviewInProgressHyperspace,
  overviewReadyHyperspace,
  overviewStaleHyperspace,
  partiallyInaccessibleHyperspace,
  readyHyperspace,
  singleMemberHyperspace,
  spaces,
  tokenUsageHyperspace,
} from './fixtures/hyperspaceDetail';

process.env.TZ = 'UTC';

vi.mock('../src/api/client', async (importOriginal) => {
  const original = await importOriginal<typeof import('../src/api/client')>();
  return {
    ...original,
    api: {
      getHyperspace: vi.fn(),
      listSpaces: vi.fn(),
      getConfig: vi.fn(),
      updateHyperspace: vi.fn(),
      deleteHyperspace: vi.fn(),
      getHyperspaceOverviewDocument: vi.fn(),
      generateHyperspaceOverview: vi.fn(),
    },
  };
});

vi.mock('../src/components/MermaidBlock', () => ({
  default: ({ chart }: { chart: string }) => <div data-testid="mermaid-block">{chart}</div>,
}));

const { api } = await import('../src/api/client');
const text = en.hyperspaceDetail;

function LocationProbe() {
  const location = useLocation();
  return <div data-testid="location">{location.pathname + location.search}</div>;
}

function renderPage() {
  const queryClient = new QueryClient({ defaultOptions: { queries: { retry: false } } });
  const invalidateQueries = vi.spyOn(queryClient, 'invalidateQueries');
  const view = render(
    <QueryClientProvider client={queryClient}>
      <MemoryRouter initialEntries={[`/hyperspaces/${HYPERSPACE_ID}`]}>
        <Routes>
          <Route path="/hyperspaces/:hyperspaceId" element={<HyperspaceDetail />} />
          <Route path="*" element={<LocationProbe />} />
        </Routes>
      </MemoryRouter>
    </QueryClientProvider>,
  );
  return { ...view, queryClient, invalidateQueries };
}

// React ids and Cloudscape's analytics ids come from global counters and clocks, so they depend on
// how many tests ran before; replace them to keep the golden files independent of test order.
// Icon drawings are collapsed: the icon is still pinned by its class name.
function goldenOf(...elements: Element[]): string {
  return elements
    .map((element) => prettyDOM(element, Infinity, { highlight: false }) as string)
    .join('\n')
    .replace(/:r[0-9a-z]+:/g, ':rN:')
    .replace(/(data-analytics-[a-z-]+-(?:id|mark))="[^"]*"/g, '$1="N"')
    .replace(/<svg\b[\s\S]*?<\/svg>/g, '<svg />');
}

// The whole page, including the modal dialogs rendered outside the page container.
function pageGolden(): string {
  return goldenOf(...Array.from(document.body.children));
}

// Both tab panels are in the DOM; the selected tab names the visible one.
function tabPanelGolden(): string {
  const selectedTab = screen.getAllByRole('tab').find((tab) => tab.getAttribute('aria-selected') === 'true');
  return goldenOf(document.getElementById(selectedTab!.getAttribute('aria-controls')!)!);
}

function dialogGolden(header: string): string {
  return goldenOf(dialogWithHeader(header));
}

async function renderReadyPage() {
  const view = renderPage();
  await screen.findByRole('heading', { level: 1, name: 'Platform' });
  // The member tables come from a second query; until it lands they read as empty.
  await waitFor(() => expect(view.queryClient.isFetching()).toBe(0));
  return view;
}

function isDisabled(element: HTMLElement): boolean {
  return (element as HTMLButtonElement).disabled || element.getAttribute('aria-disabled') === 'true';
}

function escaped(literal: string): RegExp {
  return new RegExp(literal.replace(/[.*+?^${}()|[\]\\]/g, '\\$&'));
}

function dialogWithHeader(header: string): HTMLElement {
  return screen.getByText(header).closest('[role="dialog"]') as HTMLElement;
}

function rowOf(table: HTMLElement, name: string): HTMLElement {
  return within(table).getByText(name).closest('tr') as HTMLElement;
}

function button(name: string | RegExp): HTMLElement {
  return screen.getByRole('button', { name });
}

async function openMembersTab(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('tab', { name: text.tabMembers }));
}

function clipboardSpy() {
  const writeText = vi.fn().mockResolvedValue(undefined);
  Object.defineProperty(navigator, 'clipboard', { value: { writeText }, configurable: true });
  return writeText;
}

beforeEach(() => {
  vi.mocked(api.getHyperspace).mockResolvedValue(readyHyperspace);
  vi.mocked(api.listSpaces).mockResolvedValue(spaces);
  vi.mocked(api.getConfig).mockResolvedValue({ overview_generation_enabled: true } as never);
  vi.mocked(api.updateHyperspace).mockResolvedValue(readyHyperspace);
  vi.mocked(api.deleteHyperspace).mockResolvedValue({});
  vi.mocked(api.generateHyperspaceOverview).mockResolvedValue({});
  vi.mocked(api.getHyperspaceOverviewDocument).mockImplementation(async (_id, key) => overviewDocContents[key]);
});

describe('HyperspaceDetail tabs and details', () => {
  it('renders_tabs_overview_and_members', async () => {
    const user = userEvent.setup();
    await renderReadyPage();

    expect(api.getHyperspace).toHaveBeenCalledWith(HYPERSPACE_ID);
    const tabs = screen.getAllByRole('tab');
    expect(tabs.map((tab) => tab.textContent)).toEqual([text.tabOverview, text.tabMembers]);
    expect(screen.getByRole('tab', { name: text.tabOverview })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByText('dev@example.com')).toBeInTheDocument();
    expect(screen.getByText(HYPERSPACE_ID)).toBeInTheDocument();
    expect(screen.getByText(text.noOverviewYet)).toBeInTheDocument();
    expect(pageGolden()).toMatchSnapshot('overview tab, no overview yet');

    await openMembersTab(user);
    expect(screen.getByRole('tab', { name: text.tabMembers })).toHaveAttribute('aria-selected', 'true');
    expect(screen.getByRole('button', { name: text.saveChanges })).toBeInTheDocument();
    expect(pageGolden()).toMatchSnapshot('members tab, clean');
  });

  it('shows the missing-details placeholders and the warnings for invalid and inaccessible members', async () => {
    vi.mocked(api.getHyperspace).mockResolvedValue({
      ...invalidHyperspace,
      created_by: undefined,
      updated_at: undefined,
      inaccessible_space_ids: ['sp-alpha'],
    });
    await renderReadyPage();

    expect(screen.getByText(text.invalidHeader)).toBeInTheDocument();
    expect(screen.getByText(text.noAccessHeader)).toBeInTheDocument();
    expect(screen.getByText(/You can't read 1 member space: sp-alpha\./)).toBeInTheDocument();
    expect(pageGolden()).toMatchSnapshot('invalid and inaccessible warnings');
  });

  it('navigates back to the list and through the breadcrumbs', async () => {
    const user = userEvent.setup();
    await renderReadyPage();

    await user.click(button(text.backToHyperspaces));
    expect(screen.getByTestId('location')).toHaveTextContent('/hyperspaces');
  });

  it('follows the root breadcrumb', async () => {
    const user = userEvent.setup();
    await renderReadyPage();

    await user.click(screen.getByRole('link', { name: en.common.breadcrumbRoot }));
    expect(screen.getByTestId('location').textContent).toBe('/');
  });
});

describe('HyperspaceDetail overview states', () => {
  it('overview_states: in_progress shows the step counter and progress', async () => {
    vi.mocked(api.getHyperspace).mockResolvedValue(overviewInProgressHyperspace);
    await renderReadyPage();

    expect(screen.getByText('Generating… (step 1 of 3)')).toBeInTheDocument();
    expect(screen.getByText(text.progressNote)).toBeInTheDocument();
    expect(screen.queryByRole('button', { name: text.generateOverview })).not.toBeInTheDocument();
    expect(tabPanelGolden()).toMatchSnapshot('overview in progress');
  });

  it('overview_states: in_progress with no finished step says it is ensuring member overviews', async () => {
    vi.mocked(api.getHyperspace).mockResolvedValue(overviewEnsuringHyperspace);
    await renderReadyPage();

    expect(screen.getByText(text.ensuring)).toBeInTheDocument();
  });

  it('overview_states: failed shows the error message or the default', async () => {
    vi.mocked(api.getHyperspace).mockResolvedValue(overviewFailedHyperspace);
    const first = await renderReadyPage();

    expect(screen.getByText(text.failedHeader)).toBeInTheDocument();
    expect(screen.getByText('Bedrock throttled the request')).toBeInTheDocument();
    expect(tabPanelGolden()).toMatchSnapshot('overview failed');
    first.unmount();

    vi.mocked(api.getHyperspace).mockResolvedValue(overviewFailedWithoutMessageHyperspace);
    await renderReadyPage();
    expect(screen.getByText(text.failedDefault)).toBeInTheDocument();
  });

  it('overview_states: stale lists every reason, linking only the spaces that still exist', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getHyperspace).mockResolvedValue(overviewStaleHyperspace);
    await renderReadyPage();

    expect(screen.getByText(text.staleHeader)).toBeInTheDocument();
    expect(screen.getByText(/code changed \(01234567 → fedcba98\)/)).toBeInTheDocument();
    expect(screen.getByText(/code changed \(unknown → unknown\)/)).toBeInTheDocument();
    expect(screen.getByText(escaped(text.staleMemberAdded))).toBeInTheDocument();
    expect(screen.getByText(escaped(text.staleMemberRemoved))).toBeInTheDocument();
    expect(screen.getByText(escaped(text.staleSpaceMissing))).toBeInTheDocument();
    expect(screen.getByText(escaped(text.staleNotReady))).toBeInTheDocument();

    expect(screen.queryByRole('link', { name: 'Old service' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'sp-gone' })).not.toBeInTheDocument();
    // The golden holds the first document, which arrives after the page itself.
    await screen.findByText('The system has', { exact: false }, { timeout: 5000 });
    expect(tabPanelGolden()).toMatchSnapshot('overview stale');

    await user.click(screen.getByRole('link', { name: 'Alpha service' }));
    expect(screen.getByTestId('location')).toHaveTextContent('/spaces/sp-alpha?tab=overview-docs');
  });

  it('overview_states: docs loaded renders the active document and the cards', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getHyperspace).mockResolvedValue(overviewReadyHyperspace);
    await renderReadyPage();

    await screen.findByText('The system has', { exact: false });
    expect(api.getHyperspaceOverviewDocument).toHaveBeenCalledWith(HYPERSPACE_ID, 'system_overview');
    expect(api.getHyperspaceOverviewDocument).toHaveBeenCalledWith(HYPERSPACE_ID, 'space_interconnections');
    expect(screen.getByTestId('mermaid-block')).toHaveTextContent('graph TD');
    expect(screen.queryByRole('heading', { name: 'Platform overview' })).not.toBeInTheDocument();
    expect(tabPanelGolden()).toMatchSnapshot('overview docs loaded, first card active');

    await user.click(screen.getByRole('button', { name: 'View Space interconnections' }));
    expect(await screen.findByText('alpha calls beta')).toBeInTheDocument();
    expect(api.getHyperspaceOverviewDocument).toHaveBeenCalledTimes(2);
    expect(tabPanelGolden()).toMatchSnapshot('overview docs loaded, second card active');
  });

  it('overview_states: the cards switch documents from the keyboard', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getHyperspace).mockResolvedValue(overviewReadyHyperspace);
    await renderReadyPage();
    await screen.findByText('The system has', { exact: false });

    screen.getByRole('button', { name: 'View Space interconnections' }).focus();
    await user.keyboard('{Enter}');
    expect(await screen.findByText('alpha calls beta')).toBeInTheDocument();
  });

  it('overview_states: combined copy assembles the title and every section', async () => {
    const user = userEvent.setup();
    const writeText = clipboardSpy();
    vi.mocked(api.getHyperspace).mockResolvedValue(overviewReadyHyperspace);
    await renderReadyPage();
    await screen.findByText('The system has', { exact: false });

    await waitFor(() => expect(isDisabled(button(text.copyMarkdown))).toBe(false));
    await user.click(button(text.copyMarkdown));

    expect(writeText).toHaveBeenCalledTimes(1);
    expect(writeText.mock.calls[0][0]).toBe(
      [
        '# Platform — Hyperspace Overview',
        '',
        '## System overview',
        '',
        'The system has **two** services.\n\n```mermaid\ngraph TD\n  A-->B\n```',
        '',
        '## Space interconnections',
        '',
        '- alpha calls beta',
        '',
      ].join('\n'),
    );
  });

  it('overview_states: a failed document load shows the prefixed error and can be retried', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getHyperspace).mockResolvedValue(overviewReadyHyperspace);
    vi.mocked(api.getHyperspaceOverviewDocument).mockImplementation(async (_id, key) => {
      if (key === 'system_overview') throw new Error('boom');
      return overviewDocContents[key];
    });
    await renderReadyPage();

    expect(await screen.findByText('Failed to load overview document: boom')).toBeInTheDocument();
    expect(screen.getByText(text.docLoadFailed)).toBeInTheDocument();
    expect(tabPanelGolden()).toMatchSnapshot('overview document load failed');

    vi.mocked(api.getHyperspaceOverviewDocument).mockImplementation(async (_id, key) => overviewDocContents[key]);
    await user.click(button(text.tryAgain));
    expect(await screen.findByText('The system has', { exact: false })).toBeInTheDocument();
  });

  it('overview_states: an authorization denial on a document shows the inaccessible spaces', async () => {
    vi.mocked(api.getHyperspace).mockResolvedValue(overviewReadyHyperspace);
    vi.mocked(api.getHyperspaceOverviewDocument).mockRejectedValue(
      new ApiError(403, {
        error: 'hyperspace_access_denied',
        message: 'No access',
        inaccessible_space_ids: ['sp-beta'],
      }),
    );
    await renderReadyPage();

    expect(await screen.findByText('No access Inaccessible spaces: sp-beta.')).toBeInTheDocument();
  });

  it('overview_states: generation disabled on the instance disables the generate button', async () => {
    vi.mocked(api.getConfig).mockResolvedValue({ overview_generation_enabled: false } as never);
    await renderReadyPage();

    await waitFor(() => expect(isDisabled(button(text.generateOverview))).toBe(true));
    expect(tabPanelGolden()).toMatchSnapshot('overview generation disabled');
  });

  it('overview_states: a failing config request leaves generation enabled', async () => {
    vi.mocked(api.getConfig).mockRejectedValue(new Error('config down'));
    await renderReadyPage();

    expect(api.getConfig).toHaveBeenCalledTimes(1);
    expect(isDisabled(button(text.generateOverview))).toBe(false);
  });

  it('overview_states: in progress, the hyperspace is polled every five seconds', async () => {
    vi.mocked(api.getHyperspace).mockResolvedValue(overviewInProgressHyperspace);
    vi.useFakeTimers({ toFake: ['setInterval', 'clearInterval'] });
    try {
      const { invalidateQueries } = renderPage();
      await vi.waitFor(() => expect(screen.getByText('Generating… (step 1 of 3)')).toBeInTheDocument());
      const callsBefore = vi.mocked(api.getHyperspace).mock.calls.length;
      invalidateQueries.mockClear();

      await vi.advanceTimersByTimeAsync(5000);

      expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ['hyperspace', HYPERSPACE_ID] });
      await vi.waitFor(() => expect(vi.mocked(api.getHyperspace).mock.calls.length).toBeGreaterThan(callsBefore));
    } finally {
      vi.useRealTimers();
    }
  });
});

describe('HyperspaceDetail overview generation', () => {
  it('generate_overview_confirm_calls_api', async () => {
    const user = userEvent.setup();
    const { invalidateQueries } = await renderReadyPage();

    await user.click(button(text.generateOverview));
    await screen.findByText(text.confirmHeader);
    const dialog = dialogWithHeader(text.confirmHeader);
    expect(within(dialog).getByText(text.confirmHeader)).toBeInTheDocument();
    expect(within(dialog).getByText(text.confirmWarning)).toBeInTheDocument();
    expect(within(dialog).getByText(text.confirmBodyPrefix, { exact: false })).toBeInTheDocument();
    expect(dialogGolden(text.confirmHeader)).toMatchSnapshot('generate confirmation dialog');
    expect(api.generateHyperspaceOverview).not.toHaveBeenCalled();

    await user.click(within(dialog).getByRole('button', { name: text.generate }));

    await waitFor(() => expect(api.generateHyperspaceOverview).toHaveBeenCalledWith(HYPERSPACE_ID));
    await waitFor(() =>
      expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ['hyperspace', HYPERSPACE_ID] }),
    );
    await waitFor(() => expect(api.getHyperspace).toHaveBeenCalledTimes(2));
  });

  it('generate_overview_cancel_does_not_call_api', async () => {
    const user = userEvent.setup();
    await renderReadyPage();

    await user.click(button(text.generateOverview));
    const dialog = dialogWithHeader(text.confirmHeader);
    await user.click(within(dialog).getByRole('button', { name: en.common.cancel }));

    expect(api.generateHyperspaceOverview).not.toHaveBeenCalled();
  });

  it('generate_overview_failure_shows_a_flash', async () => {
    const user = userEvent.setup();
    vi.mocked(api.generateHyperspaceOverview).mockRejectedValue(new Error('quota'));
    await renderReadyPage();

    await user.click(button(text.generateOverview));
    const dialog = dialogWithHeader(text.confirmHeader);
    await user.click(within(dialog).getByRole('button', { name: text.generate }));

    expect(await screen.findByText('Failed to start overview generation: quota')).toBeInTheDocument();
  });

  it('regenerate_when_current_explains_the_overview_is_up_to_date', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getHyperspace).mockResolvedValue(overviewCurrentHyperspace);
    await renderReadyPage();
    await screen.findByText('The system has', { exact: false });

    await user.click(button(text.regenerate));
    const dialog = dialogWithHeader(text.confirmHeader);
    expect(within(dialog).getByText(text.confirmUpToDate)).toBeInTheDocument();

    await user.click(within(dialog).getByRole('button', { name: text.generate }));
    await waitFor(() => expect(api.generateHyperspaceOverview).toHaveBeenCalledWith(HYPERSPACE_ID));
  });
});

describe('HyperspaceDetail members', () => {
  it('members_add_remove_save_calls_update_with_ids', async () => {
    const user = userEvent.setup();
    const { invalidateQueries } = await renderReadyPage();
    await openMembersTab(user);

    const saveButton = button(text.saveChanges);
    expect(isDisabled(saveButton)).toBe(true);

    const membersTable = screen.getAllByRole('table')[0];
    await user.click(within(membersTable).getAllByRole('button', { name: text.remove })[0]);
    expect(isDisabled(button(text.saveChanges))).toBe(false);
    expect(within(membersTable).queryByText('Alpha service')).not.toBeInTheDocument();

    const addTable = screen.getAllByRole('table')[1];
    await user.click(within(rowOf(addTable, 'Gamma service')).getByRole('button', { name: text.add }));
    expect(tabPanelGolden()).toMatchSnapshot('members tab, dirty');

    await user.click(button(text.saveChanges));

    await waitFor(() =>
      expect(api.updateHyperspace).toHaveBeenCalledWith(HYPERSPACE_ID, {
        space_ids: ['sp-beta', 'sp-gamma'],
      }),
    );
    expect(await screen.findByText(text.flashUpdated)).toBeInTheDocument();
    await waitFor(() =>
      expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ['hyperspace', HYPERSPACE_ID] }),
    );
    expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ['hyperspaces'] });
  });

  it('members_bulk_selection_removes_and_adds_several_spaces', async () => {
    const user = userEvent.setup();
    await renderReadyPage();
    await openMembersTab(user);

    const [membersTable, addTable] = screen.getAllByRole('table');
    expect(isDisabled(button(text.removeSelected))).toBe(true);
    await user.click(within(membersTable).getAllByRole('checkbox')[1]);
    await user.click(button(text.removeSelected));
    expect(within(membersTable).queryByText('Alpha service')).not.toBeInTheDocument();
    expect(within(membersTable).getByText('Beta service')).toBeInTheDocument();

    await user.click(within(addTable).getAllByRole('checkbox')[1]);
    await user.click(button(text.addSelected));
    expect(within(membersTable).getByText('Alpha service')).toBeInTheDocument();
  });

  it('save_disabled_below_minimum', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getHyperspace).mockResolvedValue(singleMemberHyperspace);
    await renderReadyPage();
    await openMembersTab(user);

    const membersTable = screen.getAllByRole('table')[0];
    await user.click(within(membersTable).getByRole('button', { name: text.remove }));

    expect(isDisabled(button(text.saveChanges))).toBe(true);
    expect(isDisabled(button(text.discardChanges))).toBe(false);
    expect(screen.getByText('A hyperspace needs at least 1 space.')).toBeInTheDocument();
    expect(tabPanelGolden()).toMatchSnapshot('members tab, below the minimum');
    expect(api.updateHyperspace).not.toHaveBeenCalled();
  });

  it('reset_restores_baseline', async () => {
    const user = userEvent.setup();
    await renderReadyPage();
    await openMembersTab(user);

    const [membersTable, addTable] = screen.getAllByRole('table');
    await user.click(within(rowOf(membersTable, 'Beta service')).getByRole('button', { name: text.remove }));
    await user.click(within(rowOf(addTable, 'Gamma service')).getByRole('button', { name: text.add }));
    expect(within(membersTable).queryByText('Beta service')).not.toBeInTheDocument();

    await user.click(button(text.discardChanges));

    expect(within(membersTable).getByText('Alpha service')).toBeInTheDocument();
    expect(within(membersTable).getByText('Beta service')).toBeInTheDocument();
    expect(within(membersTable).queryByText('Gamma service')).not.toBeInTheDocument();
    expect(isDisabled(button(text.saveChanges))).toBe(true);
    expect(isDisabled(button(text.discardChanges))).toBe(true);
  });

  it('save_failure_shows_the_error_and_keeps_the_edit', async () => {
    const user = userEvent.setup();
    vi.mocked(api.updateHyperspace).mockRejectedValue(new Error('conflict'));
    await renderReadyPage();
    await openMembersTab(user);

    const membersTable = screen.getAllByRole('table')[0];
    await user.click(within(membersTable).getAllByRole('button', { name: text.remove })[0]);
    await user.click(button(text.saveChanges));

    expect(await screen.findByText('conflict')).toBeInTheDocument();
    expect(isDisabled(button(text.saveChanges))).toBe(false);
  });

  it('member_status_access_and_links_follow_the_space_state', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getHyperspace).mockResolvedValue({
      ...invalidHyperspace,
      space_ids: ['sp-alpha', 'sp-beta', 'sp-gamma', 'sp-delta', 'sp-missing'],
      inaccessible_space_ids: ['sp-beta'],
      spaces: [],
    });
    await renderReadyPage();
    await openMembersTab(user);

    expect(screen.getByRole('link', { name: 'Alpha service' })).toHaveAttribute('href', '/spaces/sp-alpha');
    expect(screen.queryByRole('link', { name: 'Beta service' })).not.toBeInTheDocument();
    expect(screen.queryByRole('link', { name: 'sp-missing' })).not.toBeInTheDocument();
    expect(screen.getByText(en.common.statusDeleted, { selector: 'span' })).toBeInTheDocument();
    expect(screen.getByText(text.accessNo)).toBeInTheDocument();
    expect(screen.getByText(en.common.statusAnalyzing)).toBeInTheDocument();
    expect(screen.getByText(text.statusRefreshFailed)).toBeInTheDocument();
    expect(tabPanelGolden()).toMatchSnapshot('members tab, mixed member states');

    await user.click(screen.getByRole('link', { name: 'Alpha service' }));
    expect(screen.getByTestId('location')).toHaveTextContent('/spaces/sp-alpha');
  });

  it('members_filter_and_paginate', async () => {
    const user = userEvent.setup();
    vi.mocked(api.listSpaces).mockResolvedValue([...spaces, ...manySpaces]);
    await renderReadyPage();
    await openMembersTab(user);

    const [membersTable, addTable] = screen.getAllByRole('table');
    expect(within(addTable).getAllByRole('button', { name: text.add })).toHaveLength(10);
    expect(within(addTable).queryByText('Bulk space 11')).not.toBeInTheDocument();

    await user.click(screen.getAllByRole('button', { name: text.pageNext })[1]);
    expect(await within(addTable).findByText('Bulk space 11')).toBeInTheDocument();

    await user.type(screen.getByPlaceholderText(text.findToAddPlaceholder), 'bulk space 03');
    expect(within(addTable).getByText('Bulk space 03')).toBeInTheDocument();
    expect(within(addTable).queryByText('Bulk space 04')).not.toBeInTheDocument();

    await user.type(screen.getByPlaceholderText(text.findMembersPlaceholder), 'SP-BETA');
    expect(within(membersTable).getByText('Beta service')).toBeInTheDocument();
    expect(within(membersTable).queryByText('Alpha service')).not.toBeInTheDocument();
  });

  it('members_empty_states', async () => {
    const user = userEvent.setup();
    vi.mocked(api.listSpaces).mockResolvedValue([]);
    await renderReadyPage();
    await openMembersTab(user);

    expect(screen.getByText(text.availableEmpty)).toBeInTheDocument();
    expect(screen.getAllByText('—').length).toBeGreaterThan(0);
  });
});

describe('HyperspaceDetail deletion', () => {
  it('delete_confirm_calls_api_and_navigates', async () => {
    const user = userEvent.setup();
    const { invalidateQueries } = await renderReadyPage();

    await user.click(screen.getAllByRole('button', { name: text.delete })[0]);
    const dialog = dialogWithHeader(text.deleteHeader);
    expect(within(dialog).getByText(text.deleteHeader)).toBeInTheDocument();
    expect(dialogGolden(text.deleteHeader)).toMatchSnapshot('delete confirmation dialog');

    await user.click(within(dialog).getByRole('button', { name: text.delete }));

    await waitFor(() => expect(api.deleteHyperspace).toHaveBeenCalledWith(HYPERSPACE_ID));
    expect(invalidateQueries).toHaveBeenCalledWith({ queryKey: ['hyperspaces'] });
    expect(await screen.findByTestId('location')).toHaveTextContent('/hyperspaces');
  });

  it('delete_cancel_closes_the_dialog_without_calling_api', async () => {
    const user = userEvent.setup();
    await renderReadyPage();

    await user.click(screen.getAllByRole('button', { name: text.delete })[0]);
    const dialog = dialogWithHeader(text.deleteHeader);
    await user.click(within(dialog).getByRole('button', { name: en.common.cancel }));

    expect(api.deleteHyperspace).not.toHaveBeenCalled();
    expect(screen.queryByTestId('location')).not.toBeInTheDocument();
  });

  it('delete_failure_shows_a_flash_and_stays_on_the_page', async () => {
    const user = userEvent.setup();
    vi.mocked(api.deleteHyperspace).mockRejectedValue(new Error('locked'));
    await renderReadyPage();

    await user.click(screen.getAllByRole('button', { name: text.delete })[0]);
    const dialog = dialogWithHeader(text.deleteHeader);
    await user.click(within(dialog).getByRole('button', { name: text.delete }));

    expect(await screen.findByText('Delete failed: locked')).toBeInTheDocument();
    expect(screen.queryByTestId('location')).not.toBeInTheDocument();
  });
});

describe('HyperspaceDetail token consumption', () => {
  it('token_consumption_rows', async () => {
    vi.mocked(api.getHyperspace).mockResolvedValue(tokenUsageHyperspace);
    await renderReadyPage();

    expect(screen.getByText(text.tokenHeader)).toBeInTheDocument();
    expect(screen.getByText('(2)')).toBeInTheDocument();
    expect(screen.getByText('Hyperspace synthesis (regenerate)')).toBeInTheDocument();
    expect(screen.getByText('Hyperspace synthesis')).toBeInTheDocument();
    expect(screen.getByText('1,250')).toBeInTheDocument();
    expect(screen.getByText('2,500')).toBeInTheDocument();
    expect(screen.getByRole('link', { name: new RegExp(text.bedrockPricing) })).toHaveAttribute(
      'href',
      'https://example.com/bedrock-pricing',
    );
    expect(tabPanelGolden()).toMatchSnapshot('token consumption');
  });

  it('token_consumption_is_absent_without_usage', async () => {
    await renderReadyPage();

    expect(screen.queryByText(text.tokenHeader)).not.toBeInTheDocument();
  });
});

describe('HyperspaceDetail loading, not found and denied', () => {
  it('shows a spinner while the hyperspace loads', async () => {
    vi.mocked(api.getHyperspace).mockReturnValue(new Promise(() => {}));
    renderPage();

    expect(await screen.findAllByText('Hyperspaces')).not.toHaveLength(0);
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
    expect(pageGolden()).toMatchSnapshot('loading');
  });

  it('not_found_and_denied_states: a 404 shows the not-found view with the server message', async () => {
    const user = userEvent.setup();
    vi.mocked(api.getHyperspace).mockRejectedValue(new ApiError(404, { message: 'Hyperspace hs-1 not found' }));
    renderPage();

    expect(await screen.findByText(text.notFoundTitle)).toBeInTheDocument();
    expect(screen.getByText('Hyperspace hs-1 not found')).toBeInTheDocument();
    expect(screen.queryByRole('tab')).not.toBeInTheDocument();
    expect(pageGolden()).toMatchSnapshot('not found');

    await user.click(button(text.backToHyperspaces));
    expect(screen.getByTestId('location')).toHaveTextContent('/hyperspaces');
  });

  it('not_found_and_denied_states: a 403 shows the denial message', async () => {
    vi.mocked(api.getHyperspace).mockRejectedValue(
      new ApiError(403, { error: 'hyperspace_access_denied', message: 'Access denied' }),
    );
    renderPage();

    expect(await screen.findByText(text.notFoundTitle)).toBeInTheDocument();
    expect(screen.getByText('Access denied')).toBeInTheDocument();
    expect(pageGolden()).toMatchSnapshot('denied');
  });

  it('not_found_and_denied_states: a request error without a message shows the default text', async () => {
    vi.mocked(api.getHyperspace).mockRejectedValue(new Error(''));
    renderPage();

    expect(await screen.findByText(text.notFoundDefault)).toBeInTheDocument();
  });

  it('a hyperspace with an inaccessible member shows the warning but still renders the tabs', async () => {
    vi.mocked(api.getHyperspace).mockResolvedValue(partiallyInaccessibleHyperspace);
    await renderReadyPage();

    expect(screen.getByText(text.noAccessHeader)).toBeInTheDocument();
    expect(screen.getAllByRole('tab')).toHaveLength(2);
  });
});
