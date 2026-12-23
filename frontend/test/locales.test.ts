import { describe, expect, it } from 'vitest';

import en from '../src/locales/en.json';
import ja from '../src/locales/ja.json';
import ko from '../src/locales/ko.json';
import { flatten, parityProblems, pluralBase, type LocaleCode } from './helpers/localeParity';

// en renders an empty caption on purpose: App.tsx tests it for falsiness to hide the caption.
const INTENTIONALLY_EMPTY: Partial<Record<LocaleCode, string[]>> = {
  en: ['nav.agentHopperCaption'],
};

const shippedLocales: Record<LocaleCode, Map<string, string>> = {
  en: flatten(en),
  ja: flatten(ja),
  ko: flatten(ko),
};

function tinyLocales(overrides: Partial<Record<LocaleCode, Record<string, string>>> = {}) {
  const base: Record<LocaleCode, Record<string, string>> = {
    en: { 'a.title': 'Title', 'a.items_one': '{{count}} item', 'a.items_other': '{{count}} items' },
    ja: { 'a.title': 'タイトル', 'a.items_other': '{{count}} 件' },
    ko: { 'a.title': '제목', 'a.items_other': '{{count}}개' },
  };
  return {
    en: new Map(Object.entries({ ...base.en, ...overrides.en })),
    ja: new Map(Object.entries({ ...base.ja, ...overrides.ja })),
    ko: new Map(Object.entries({ ...base.ko, ...overrides.ko })),
  };
}

describe('locale files', () => {
  it('assume the plural categories of each language', () => {
    const categories = (code: string) =>
      [...new Intl.PluralRules(code).resolvedOptions().pluralCategories].sort();
    expect(categories('en')).toEqual(['one', 'other']);
    expect(categories('ja')).toEqual(['other']);
    expect(categories('ko')).toEqual(['other']);
  });

  it('en, ja and ko have the same keys, plural forms, filled values and placeholders', () => {
    expect(parityProblems(shippedLocales, INTENTIONALLY_EMPTY)).toEqual([]);
  });

  it('keep the intentionally empty value listed, so the allow-list cannot go stale', () => {
    expect(shippedLocales.en.get('nav.agentHopperCaption')).toBe('');
  });
});

describe('parityProblems', () => {
  it('accepts matching locales with language-specific plural forms', () => {
    expect(parityProblems(tinyLocales(), {})).toEqual([]);
  });

  it('names a key missing from one locale', () => {
    const locales = tinyLocales();
    locales.ko.delete('a.title');
    expect(parityProblems(locales, {})).toEqual(['ko: a.title: key missing']);
  });

  it('names a plural form a language requires but lacks', () => {
    const locales = tinyLocales();
    locales.en.delete('a.items_one');
    expect(parityProblems(locales, {})).toEqual(['en: a.items: plural form _one missing']);
  });

  it('rejects a plural form a language does not use', () => {
    expect(parityProblems(tinyLocales({ ja: { 'a.items_one': 'x' } }), {})).toEqual([
      'ja: a.items: plural form _one not used by the language',
    ]);
  });

  it('rejects an empty value unless it is allow-listed', () => {
    const locales = tinyLocales({ en: { 'a.title': '' } });
    expect(parityProblems(locales, {})).toEqual(['en: a.title: empty value']);
    expect(parityProblems(locales, { en: ['a.title'] })).toEqual([]);
  });

  it('rejects a translation that drops an interpolation placeholder', () => {
    const locales = tinyLocales({ ko: { 'a.items_other': '개' } });
    expect(parityProblems(locales, {})).toEqual([
      'ko: a.items_other: placeholders {} differ from en {count}',
    ]);
  });
});

describe('pluralBase', () => {
  it('splits a plural suffix and leaves other keys alone', () => {
    expect(pluralBase('a.items_one')).toEqual({ base: 'a.items', category: 'one' });
    expect(pluralBase('a.title')).toEqual({ base: 'a.title', category: null });
  });
});
