import '@testing-library/jest-dom/vitest';
import { cleanup } from '@testing-library/react';
import { afterEach } from 'vitest';

import i18n from '../src/i18n';

await i18n.changeLanguage('en');

// A test that needs the network must mock fetch itself; spying on globalThis.fetch is undone
// after each test by restoreMocks, which puts this guard back.
globalThis.fetch = (input: RequestInfo | URL): Promise<Response> => {
  throw new Error(`unmocked fetch: ${input instanceof Request ? input.url : String(input)}`);
};

afterEach(cleanup);
