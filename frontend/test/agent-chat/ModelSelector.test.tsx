import { render, screen } from '@testing-library/react';
import userEvent from '@testing-library/user-event';
import { QueryClient, QueryClientProvider } from '@tanstack/react-query';
import createWrapper from '@cloudscape-design/components/test-utils/dom';
import { beforeEach, describe, expect, it, vi } from 'vitest';

import i18n from '../../src/i18n';
import AgentChat from '../../src/pages/AgentChat';

const apiMock = vi.hoisted(() => ({
  listSpaces: vi.fn(),
  listHyperspaces: vi.fn(),
  getConfig: vi.fn(),
  listChats: vi.fn(async () => []),
}));

vi.mock('../../src/api/client', async (importOriginal) => ({
  ...(await importOriginal<typeof import('../../src/api/client')>()),
  api: apiMock,
}));

const t = (key: string, options?: Record<string, unknown>) => i18n.t(key, options) as string;

const page = () => createWrapper(document.body);
const modelTrigger = () => page().findSelect()?.findTrigger().getElement();

function streamedReply(done: Record<string, unknown>) {
  return vi.spyOn(globalThis, 'fetch').mockImplementation(async () => {
    const body = `event: done\ndata: ${JSON.stringify(done)}\n\n`;
    return new Response(body, { status: 200 });
  });
}

async function openChat() {
  const user = userEvent.setup();
  render(
    <QueryClientProvider client={new QueryClient()}>
      <AgentChat />
    </QueryClientProvider>
  );
  const scope = page().findMultiselect()!;
  await user.click(scope.findTrigger().getElement());
  await user.click(await screen.findByRole('option', { name: new RegExp(t('agentChat.allSpaces')) }));
  return user;
}

async function ask(user: ReturnType<typeof userEvent.setup>) {
  await user.type(page().findPromptInput()!.findNativeTextarea().getElement(), 'where is billing');
  await user.click(screen.getByRole('button', { name: t('agentChat.send') }));
}

const sentBody = (fetchSpy: ReturnType<typeof streamedReply>) =>
  JSON.parse(fetchSpy.mock.calls[0][1]!.body as string);

beforeEach(() => {
  Element.prototype.scrollIntoView = vi.fn();
  apiMock.listSpaces.mockReset().mockResolvedValue([{ space_id: 'alpha', status: 'READY' }]);
  apiMock.listHyperspaces.mockReset().mockResolvedValue([]);
  apiMock.getConfig.mockReset().mockResolvedValue({
    agent_hopper_enabled: true,
    models: { allowed_models: ['model-a', 'model-b'], workloads: [{ workload: 'chat', default_model: 'model-a' }] },
  });
});

describe('the chat model selector', () => {
  it('sends the picked model and names the model that answered', async () => {
    const fetchSpy = streamedReply({ response: 'In the ledger.', model_id: 'model-b' });
    const user = await openChat();
    await user.click(modelTrigger()!);
    await user.click(screen.getByRole('option', { name: 'model-b' }));
    await ask(user);

    expect(sentBody(fetchSpy).model_id).toBe('model-b');
    expect(await screen.findByText(t('modelSelector.answeredBy', { model: 'model-b' }))).toBeInTheDocument();
  });

  it('sends no model while the deployment default is chosen', async () => {
    const fetchSpy = streamedReply({ response: 'In the ledger.' });
    const user = await openChat();
    await ask(user);

    expect(sentBody(fetchSpy)).not.toHaveProperty('model_id');
    expect(screen.queryByText(/Answered by/)).not.toBeInTheDocument();
  });

  it('shows no selector when the deployment lists no models', async () => {
    apiMock.getConfig.mockResolvedValue({ agent_hopper_enabled: true });
    await openChat();
    expect(modelTrigger()).toBeUndefined();
  });
});
