import { render, screen } from '@testing-library/react';
import { afterEach, describe, expect, it } from 'vitest';

import i18n from '../src/i18n';
import CodebaseTab from '../src/pages/space-detail/CodebaseTab';
import { ComponentDetail } from '../src/pages/space-detail/ComponentDetail';

const t = (key: string, options?: Record<string, unknown>) => i18n.t(key, options) as string;

const reference = (fields: Record<string, unknown>) => ({
  kind: 'exec_pgm',
  target_name: 'PAYCALC',
  line: 4,
  status: 'resolved',
  target_ids: ['space::a.PAYCALC'],
  reason: null,
  detail: null,
  ...fields,
});

const depsData = {
  direct_dependencies: [],
  dependents: [],
  display_names: { 'space::a.PAYCALC': 'PAYCALC program', 'space::b.PAYCALC': 'old PAYCALC' },
  member_references: [
    reference({}),
    reference({ status: 'unresolved', target_name: 'IEBGENER', target_ids: [], reason: 'not_in_space' }),
    reference({ status: 'ambiguous', kind: 'copy', target_ids: ['space::a.PAYCALC', 'space::b.PAYCALC'] }),
  ],
};

function renderDetail(references: unknown) {
  return render(
    <ComponentDetail
      component={{ name: 'CALC', type: 'function', language: 'jcl' }}
      flowData={null}
      depsData={{ ...depsData, member_references: references }}
      loading={false}
      flowLoading={false}
      depsLoading={false}
      onTraceFlow={() => {}}
      onShowDeps={() => {}}
    />
  );
}

function renderTab(statistics: Record<string, unknown>) {
  const space = { component_count: 1, vector_count: 0, statistics };
  return render(<CodebaseTab space={space as never} status={null} />);
}

afterEach(async () => {
  await i18n.changeLanguage('en');
});

describe('member references of a component', () => {
  it('lists each reference with its status, reason and candidates', () => {
    renderDetail(depsData.member_references);

    expect(screen.getByText(t('memberRefs.title'))).toBeInTheDocument();
    expect(screen.getByText(t('memberRefs.status.unresolved'))).toBeInTheDocument();
    expect(screen.getByText(t('memberRefs.reason.not_in_space'))).toBeInTheDocument();
    expect(screen.getByText('IEBGENER')).toBeInTheDocument();
    expect(screen.getByText(/PAYCALC program, old PAYCALC/)).toBeInTheDocument();
  });

  it('shows no section for a component without references', () => {
    renderDetail([]);

    expect(screen.queryByText(t('memberRefs.title'))).not.toBeInTheDocument();
  });

  it.each(['ja', 'ko'])('shows no raw keys in %s', async (language) => {
    await i18n.changeLanguage(language);
    renderDetail(depsData.member_references);

    expect(document.body.textContent).not.toContain('memberRefs.');
  });
});

describe('the member reference problem count of a space', () => {
  it.each(['en', 'ja', 'ko'])('is shown in %s when there are problems', async (language) => {
    await i18n.changeLanguage(language);
    renderTab({ member_reference_problem_count: 2 });

    expect(screen.getByText(t('memberRefs.problemCount', { count: 2 }))).toBeInTheDocument();
    expect(document.body.textContent).not.toContain('memberRefs.');
  });

  it('is left out when there is none', () => {
    renderTab({});

    expect(screen.queryByText(/member reference/)).not.toBeInTheDocument();
  });
});
