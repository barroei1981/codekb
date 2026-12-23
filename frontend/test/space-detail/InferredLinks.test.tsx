import { render, screen } from '@testing-library/react';
import { describe, expect, it } from 'vitest';

import i18n from '../../src/i18n';
import { ComponentDetail } from '../../src/pages/space-detail/ComponentDetail';

const t = (key: string) => i18n.t(key) as string;

const flowData = {
  link_basis: 'inferred_from_source_names',
  flow_steps: [
    { caller: 'checkout', component: 'price_order', depth: 0, name_ambiguous: false },
    { caller: 'price_order', component: 'compute_total', depth: 1, name_ambiguous: true },
  ],
};

const depsData = {
  link_basis: 'inferred_from_source_names',
  name_ambiguous: true,
  direct_dependencies: ['price_order', 'compute_total'],
  ambiguous_dependencies: ['compute_total'],
  dependents: [],
};

function renderDetail(flow: unknown, deps: unknown) {
  return render(
    <ComponentDetail
      component={{ name: 'checkout', type: 'function', language: 'python' }}
      flowData={flow as never}
      depsData={deps as never}
      loading={false}
      flowLoading={false}
      depsLoading={false}
      onTraceFlow={() => {}}
      onShowDeps={() => {}}
    />
  );
}

describe('inferred call links of a component', () => {
  it('says a flow is inferred and marks the step on a shared name', () => {
    const { container } = renderDetail(flowData, null);

    expect(screen.getByText(t('spaceDetail.inferredLinks'))).toBeInTheDocument();
    const lines = container.querySelector('pre')!.textContent!.split('\n');
    expect(lines[0]).not.toContain(t('spaceDetail.sharedName'));
    expect(lines[1]).toContain(t('spaceDetail.sharedName'));
  });

  it('says dependencies are inferred, marks shared names and warns about callers', () => {
    renderDetail(null, depsData);

    expect(screen.getByText(t('spaceDetail.inferredLinks'))).toBeInTheDocument();
    expect(screen.getByText(`compute_total (${t('spaceDetail.sharedName')})`)).toBeInTheDocument();
    expect(screen.getByText('price_order')).toBeInTheDocument();
    expect(screen.getByText(t('spaceDetail.sharedNameCallers'))).toBeInTheDocument();
  });
});
