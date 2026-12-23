import { render, screen, waitFor, within } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { afterEach, beforeEach, describe, expect, it, vi } from 'vitest';

import { ApiError } from '../../src/api/client';
import i18n from '../../src/i18n';
import AgentChat from '../../src/pages/AgentChat';

const apiMock = vi.hoisted(() => ({
  listSpaces: vi.fn(),
  listHyperspaces: vi.fn(),
  getConfig: vi.fn(),
  listChats: vi.fn(),
  getChat: vi.fn(),
  deleteChat: vi.fn(),
}));

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  api: apiMock,
}));

const t = (key: string, options?: Record<string, unknown>) => i18n.t(key, options) as string;
const page = () => createWrapper(document.body);
const promptInput = () => page().findPromptInput()!.findNativeTextarea().getElement() as HTMLTextAreaElement;
const stopButton = () => screen.queryByRole('button', { name: t('agentChat.stop') });

const summary = (chatId: string, title: string, updatedAt: string, stopped = false) => ({
  chat_id: chatId,
  title,
  model_id: null,
  updated_at: updatedAt,
  stopped,
});

const savedChat = {
  ...summary('c2', 'Billing flow', '2026-03-02T10:00:00Z'),
  created_at: '2026-03-02T09:00:00Z',
  history: [
    { role: 'user', content: 'where is billing' },
    { role: 'assistant', content: 'In the ledger.' },
  ],
  mode: 'chat',
  space_ids: ['alpha'],
};

const event = (name: string, data: unknown) => new TextEncoder().encode(`event: ${name}\ndata: ${JSON.stringify(data)}\n\n`);

/** A reply that sends some text and then stays open until the client gives up. */
function hangingReply(text: string, chatId?: string) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async (_input, options) => {
    const body = new ReadableStream({
      start(controller) {
        if (chatId) controller.enqueue(event('chat', { chat_id: chatId }));
        controller.enqueue(event('text', { text }));
        options!.signal!.addEventListener('abort', () => controller.error(new DOMException('aborted', 'AbortError')));
      },
    });
    return new Response(body, { status: 200 });
  });
}

function doneReply(data: Record<string, unknown>) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async () => new Response(event('done', data), { status: 200 }));
}

function renderChat() {
  render(
    <QueryClientProvider client={new QueryClient({ defaultOptions: { queries: { retry: false } } })}>
      <AgentChat />
    </QueryClientProvider>
  );
  return userEvent.setup();
}

async function chooseAllSpaces(user: ReturnType<typeof userEvent.setup>) {
  await user.click(page().findMultiselect()!.findTrigger().getElement());
  await user.click(await screen.findByRole('option', { name: new RegExp(t('agentChat.allSpaces')) }));
}

async function ask(user: ReturnType<typeof userEvent.setup>, question: string) {
  await user.type(promptInput(), question);
  await user.click(screen.getByRole('button', { name: t('agentChat.send') }));
}

async function openHistory(user: ReturnType<typeof userEvent.setup>) {
  await user.click(screen.getByRole('button', { name: t('chatHistory.title') }));
}

const sentBody = (fetchSpy: ReturnType<typeof doneReply>, call = 0) =>
  JSON.parse(fetchSpy.mock.calls[call][1]!.body as string);

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
  apiMock.listSpaces.mockReset().mockResolvedValue([{ space_id: 'alpha', space_name: 'Alpha', status: 'READY' }]);
  apiMock.listHyperspaces.mockReset().mockResolvedValue([]);
  apiMock.getConfig.mockReset().mockResolvedValue({ agent_hopper_enabled: true });
  apiMock.listChats.mockReset().mockResolvedValue([]);
  apiMock.getChat.mockReset().mockResolvedValue(savedChat);
  apiMock.deleteChat.mockReset().mockResolvedValue(undefined);
});

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('stopping an answer', () => {
  it('offers no stop control while nothing is streaming', async () => {
    doneReply({ response: 'Done.' });
    const user = renderChat();
    await chooseAllSpaces(user);
    expect(stopButton()).not.toBeInTheDocument();
    await ask(user, 'hello');
    await screen.findByText('Done.');
    expect(stopButton()).not.toBeInTheDocument();
  });

  it('keeps the partial answer, says it is incomplete and enables the input', async () => {
    const fetchSpy = hangingReply('The ledger starts in');
    const user = renderChat();
    await chooseAllSpaces(user);
    await ask(user, 'where is billing');
    await screen.findByText('The ledger starts in');
    await user.click(stopButton()!);

    expect(await screen.findByText(t('agentChat.stoppedNote'))).toBeInTheDocument();
    expect(screen.getByText('The ledger starts in')).toBeInTheDocument();
    expect(stopButton()).not.toBeInTheDocument();
    expect(promptInput()).toBeEnabled();

    await ask(user, 'go on');
    expect(sentBody(fetchSpy, 1).history).toEqual([
      { role: 'user', content: 'where is billing' },
      { role: 'assistant', content: 'The ledger starts in' },
    ]);
  });
});

describe('the id of a new chat', () => {
  async function askAndStop(user: ReturnType<typeof userEvent.setup>) {
    await chooseAllSpaces(user);
    await ask(user, 'where is billing');
    await screen.findByText('The ledger starts in');
    await user.click(stopButton()!);
    await screen.findByText(t('agentChat.stoppedNote'));
  }

  it('is kept after a stop, so the next question continues that chat', async () => {
    const fetchSpy = hangingReply('The ledger starts in', 'c5');
    const user = renderChat();
    await askAndStop(user);

    await ask(user, 'go on');

    expect(sentBody(fetchSpy, 0).chat_id).toBeUndefined();
    expect(sentBody(fetchSpy, 1).chat_id).toBe('c5');
  });

  /** A reply that announces its chat and then ends the way `end` says. */
  const brokenReply = (end: (controller: ReadableStreamDefaultController) => void) =>
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      let pulls = 0;
      const body = new ReadableStream({
        pull(controller) {
          if (pulls++ === 0) controller.enqueue(event('chat', { chat_id: 'c5' }));
          else end(controller);
        },
      });
      return new Response(body, { status: 200 });
    });

  it('is kept when the connection drops, since the server saves what it sent', async () => {
    const fetchSpy = brokenReply((controller) => controller.error(new TypeError('network lost')));
    const user = renderChat();
    await chooseAllSpaces(user);
    await ask(user, 'hello');
    await screen.findByText('network lost');

    await ask(user, 'again');

    expect(sentBody(fetchSpy, 1).chat_id).toBe('c5');
  });

  it('is not used when the answer failed and nothing was saved', async () => {
    const fetchSpy = brokenReply((controller) => {
      controller.enqueue(event('error', { error: 'model failed' }));
      controller.close();
    });
    const user = renderChat();
    await chooseAllSpaces(user);
    await ask(user, 'hello');
    await waitFor(() => expect(screen.getByRole('button', { name: t('agentChat.send') })).toBeInTheDocument());
    await waitFor(() => expect(stopButton()).not.toBeInTheDocument());

    await ask(user, 'again');

    expect(sentBody(fetchSpy, 1).chat_id).toBeUndefined();
  });

  it('is kept when the server saved the failed answer', async () => {
    const fetchSpy = brokenReply((controller) => {
      controller.enqueue(event('error', { error: 'model failed', chat_id: 'c5' }));
      controller.close();
    });
    const user = renderChat();
    await chooseAllSpaces(user);
    await ask(user, 'hello');
    await waitFor(() => expect(apiMock.listChats).toHaveBeenCalledTimes(2));

    await ask(user, 'again');

    expect(sentBody(fetchSpy, 1).chat_id).toBe('c5');
  });

  it('is dropped when the server does not know it', async () => {
    const fetchSpy = hangingReply('The ledger starts in', 'c5');
    const user = renderChat();
    await askAndStop(user);
    fetchSpy.mockImplementation(async () =>
      new Response(JSON.stringify({ detail: 'Chat not found.' }), { status: 404 })
    );
    await ask(user, 'go on');
    await screen.findByText('Chat not found.');

    await ask(user, 'once more');

    expect(sentBody(fetchSpy, 2).chat_id).toBeUndefined();
  });
});

describe('the token usage of a stopped answer', () => {
  const usage = {
    by_model: { 'model-a': { input: 1300, output: 40 } },
    totals: { input: 1300, output: 40, total: 1340 },
    estimated: { input: 1000, output: 10 },
  };
  const stoppedChat = {
    ...savedChat,
    ...summary('c5', 'where is billing', '2026-03-02T10:00:00Z', true),
    history: [
      { role: 'user', content: 'where is billing' },
      { role: 'assistant', content: 'The ledger starts in' },
    ],
    token_usage: usage,
  };
  const estimateNote = () => t('agentChat.tokensEstimated', { input: '1,000', output: '10' });

  it('is read from the saved chat once it is there, with the estimated part named', async () => {
    apiMock.getChat.mockRejectedValueOnce(new ApiError(404, { detail: 'Chat not found.' })).mockResolvedValue(stoppedChat);
    hangingReply('The ledger starts in', 'c5');
    const user = renderChat();
    await chooseAllSpaces(user);
    await ask(user, 'where is billing');
    await screen.findByText('The ledger starts in');
    await user.click(stopButton()!);

    expect(await screen.findByText(estimateNote(), {}, { timeout: 4000 })).toBeInTheDocument();
    expect(screen.getByText(t('agentChat.tokensBadge', { total: '1,340' }))).toBeInTheDocument();
    expect(apiMock.getChat).toHaveBeenCalledWith('c5');
  });

  it('is not taken from a record written while the answer was still running', async () => {
    const running = { ...stoppedChat, pending: true, token_usage: { totals: { input: 1, output: 1, total: 2 } } };
    apiMock.getChat.mockResolvedValueOnce(running).mockResolvedValue(stoppedChat);
    hangingReply('The ledger starts in', 'c5');
    const user = renderChat();
    await chooseAllSpaces(user);
    await ask(user, 'where is billing');
    await screen.findByText('The ledger starts in');
    await user.click(stopButton()!);

    expect(await screen.findByText(estimateNote(), {}, { timeout: 4000 })).toBeInTheDocument();
    expect(apiMock.getChat).toHaveBeenCalledTimes(2);
  });

  it.each(['en', 'ja', 'ko'])('is shown when the chat is reopened, in %s', async (language) => {
    await i18n.changeLanguage(language);
    apiMock.listChats.mockResolvedValue([summary('c5', 'where is billing', '2026-03-02T10:00:00Z', true)]);
    apiMock.getChat.mockResolvedValue(stoppedChat);
    const user = renderChat();
    await openHistory(user);
    await user.click(await screen.findByRole('button', { name: 'where is billing' }));

    expect(await screen.findByText(estimateNote())).toBeInTheDocument();
    expect(estimateNote()).not.toContain('agentChat.');
  });
});

describe('a failed answer', () => {
  const failingReply = (data: Record<string, unknown>, text?: string) =>
    vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
      const chunks = [...(text ? [event('text', { text })] : []), event('error', data)];
      const body = new ReadableStream({
        start(controller) {
          chunks.forEach((chunk) => controller.enqueue(chunk));
          controller.close();
        },
      });
      return new Response(body, { status: 200 });
    });

  async function askHello(user: ReturnType<typeof userEvent.setup>) {
    await chooseAllSpaces(user);
    await ask(user, 'hello');
  }

  it.each(['en', 'ja', 'ko'])('shows the error when no text arrived, in %s', async (language) => {
    await i18n.changeLanguage(language);
    failingReply({ error: 'model failed' });
    const user = renderChat();
    await askHello(user);

    const shown = t('agentChat.answerFailed', { message: 'model failed' });
    expect(shown).not.toContain('agentChat.');
    expect(await screen.findByText(shown)).toBeInTheDocument();
  });

  it('keeps the partial answer, says it is incomplete and shows what it used', async () => {
    const fetchSpy = failingReply(
      { error: 'model failed', token_usage: { totals: { input: 100, output: 10, total: 110 } } },
      'The ledger starts in'
    );
    const user = renderChat();
    await askHello(user);

    expect(await screen.findByText(t('agentChat.failedNote'))).toBeInTheDocument();
    expect(screen.getByText('The ledger starts in')).toBeInTheDocument();
    expect(screen.getByText(t('agentChat.tokensBadge', { total: '110' }))).toBeInTheDocument();
    expect(screen.queryByText(t('agentChat.stoppedNote'))).not.toBeInTheDocument();

    await ask(user, 'again');
    expect(sentBody(fetchSpy, 1).history).toEqual([
      { role: 'user', content: 'hello' },
      { role: 'assistant', content: 'The ledger starts in' },
    ]);
  });
});

describe('past chats', () => {
  it('lists them in the server order, newest first, marking a stopped one', async () => {
    apiMock.listChats.mockResolvedValue([
      summary('c2', 'Billing flow', '2026-03-02T10:00:00Z', true),
      summary('c1', 'Older question', '2026-03-01T10:00:00Z'),
    ]);
    const user = renderChat();
    await openHistory(user);

    const titles = (await screen.findAllByRole('button', { name: /Billing flow|Older question/ }))
      .filter((button) => !button.getAttribute('aria-label'))
      .map((button) => button.textContent);
    expect(titles).toEqual(['Billing flow', 'Older question']);
    expect(screen.getAllByText(t('chatHistory.stoppedBadge'))).toHaveLength(1);
  });

  it('reopens a chat and continues it under its id', async () => {
    apiMock.listChats.mockResolvedValue([summary('c2', 'Billing flow', '2026-03-02T10:00:00Z')]);
    const fetchSpy = doneReply({ response: 'More.', chat_id: 'c2' });
    const user = renderChat();
    await openHistory(user);
    await user.click(await screen.findByRole('button', { name: 'Billing flow' }));

    expect(apiMock.getChat).toHaveBeenCalledWith('c2');
    expect(await screen.findByText('In the ledger.')).toBeInTheDocument();
    await ask(user, 'and refunds');

    expect(sentBody(fetchSpy)).toMatchObject({
      chat_id: 'c2',
      space_ids: ['alpha'],
      history: savedChat.history,
    });
  });

  it('deletes a chat only after confirmation', async () => {
    apiMock.listChats
      .mockResolvedValueOnce([summary('c2', 'Billing flow', '2026-03-02T10:00:00Z')])
      .mockResolvedValue([]);
    const user = renderChat();
    await openHistory(user);
    await user.click(await screen.findByRole('button', { name: t('chatHistory.deleteLabel', { title: 'Billing flow' }) }));
    expect(apiMock.deleteChat).not.toHaveBeenCalled();

    const dialog = screen.getByRole('dialog', { name: t('chatHistory.deleteTitle') });
    await user.click(within(dialog).getByRole('button', { name: t('chatHistory.delete') }));

    expect(apiMock.deleteChat).toHaveBeenCalledWith('c2');
    expect(await screen.findByText(t('chatHistory.empty'))).toBeInTheDocument();
  });

  it('treats an already deleted chat as deleted', async () => {
    apiMock.listChats
      .mockResolvedValueOnce([summary('c2', 'Billing flow', '2026-03-02T10:00:00Z')])
      .mockResolvedValue([]);
    apiMock.deleteChat.mockRejectedValue(new ApiError(404, { detail: 'Chat not found.' }));
    const user = renderChat();
    await openHistory(user);
    await user.click(await screen.findByRole('button', { name: t('chatHistory.deleteLabel', { title: 'Billing flow' }) }));
    await user.click(
      within(screen.getByRole('dialog', { name: t('chatHistory.deleteTitle') })).getByRole('button', {
        name: t('chatHistory.delete'),
      })
    );

    expect(await screen.findByText(t('chatHistory.empty'))).toBeInTheDocument();
    expect(screen.queryByText(t('chatHistory.deleteError'))).not.toBeInTheDocument();
  });

  it('reloads the list after a saved answer', async () => {
    doneReply({ response: 'Saved.', chat_id: 'c9' });
    const user = renderChat();
    await chooseAllSpaces(user);
    await ask(user, 'hello');
    await waitFor(() => expect(apiMock.listChats).toHaveBeenCalledTimes(2));
  });

  it('has no raw keys in Japanese', async () => {
    await i18n.changeLanguage('ja');
    const user = renderChat();
    await openHistory(user);
    expect(await screen.findByText(t('chatHistory.empty'))).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('chatHistory.');
  });
});
