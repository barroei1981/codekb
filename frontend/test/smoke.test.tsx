import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import CopyButton from '../src/components/CopyButton';
import en from '../src/locales/en.json';

describe('test setup', () => {
  it('renders CopyButton with its localized label', () => {
    render(<CopyButton text="hello" />);
    expect(screen.getByRole('button', { name: en.common.copy })).toBeInTheDocument();
  });

  it('fails an unmocked fetch instead of reaching the network', () => {
    expect(() => fetch('http://example.invalid/api')).toThrow(
      'unmocked fetch: http://example.invalid/api'
    );
  });
});
