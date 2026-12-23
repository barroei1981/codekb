export type LocaleCode = 'en' | 'ja' | 'ko';

const PLURAL_SUFFIX = /^(.*)_(zero|one|two|few|many|other)$/;
const PLACEHOLDER = /\{\{\s*([^,}\s]+)[^}]*\}\}/g;

export function flatten(node: unknown, prefix = ''): Map<string, string> {
  const flat = new Map<string, string>();
  if (typeof node === 'string') {
    flat.set(prefix, node);
  } else if (node !== null && typeof node === 'object') {
    for (const [name, child] of Object.entries(node)) {
      const childPrefix = prefix ? `${prefix}.${name}` : name;
      for (const [key, value] of flatten(child, childPrefix)) {
        flat.set(key, value);
      }
    }
  }
  return flat;
}

export function pluralBase(key: string): { base: string; category: Intl.LDMLPluralRule | null } {
  const match = PLURAL_SUFFIX.exec(key);
  if (!match) {
    return { base: key, category: null };
  }
  return { base: match[1], category: match[2] as Intl.LDMLPluralRule };
}

function placeholders(value: string): string[] {
  return [...new Set([...value.matchAll(PLACEHOLDER)].map((match) => match[1]))].sort();
}

function pluralFormsByBase(flat: Map<string, string>): Map<string, Set<string>> {
  const forms = new Map<string, Set<string>>();
  for (const key of flat.keys()) {
    const { base, category } = pluralBase(key);
    if (category) {
      forms.set(base, (forms.get(base) ?? new Set()).add(category));
    }
  }
  return forms;
}

export function parityProblems(
  locales: Record<LocaleCode, Map<string, string>>,
  intentionallyEmpty: Partial<Record<LocaleCode, string[]>>
): string[] {
  const problems: string[] = [];
  const codes = Object.keys(locales) as LocaleCode[];

  const baseKeys = new Map<LocaleCode, Set<string>>();
  const pluralForms = new Map<LocaleCode, Map<string, Set<string>>>();
  for (const code of codes) {
    baseKeys.set(code, new Set([...locales[code].keys()].map((key) => pluralBase(key).base)));
    pluralForms.set(code, pluralFormsByBase(locales[code]));
  }
  const allBaseKeys = [...new Set([...baseKeys.values()].flatMap((keys) => [...keys]))].sort();

  for (const code of codes) {
    const required = new Set(new Intl.PluralRules(code).resolvedOptions().pluralCategories);
    for (const base of allBaseKeys) {
      if (!baseKeys.get(code)!.has(base)) {
        problems.push(`${code}: ${base}: key missing`);
        continue;
      }
      const isPluralInSomeLocale = codes.some((other) => pluralForms.get(other)!.has(base));
      if (!isPluralInSomeLocale) {
        continue;
      }
      const present = pluralForms.get(code)!.get(base) ?? new Set<string>();
      for (const category of [...required].sort()) {
        if (!present.has(category)) {
          problems.push(`${code}: ${base}: plural form _${category} missing`);
        }
      }
      for (const category of [...present].sort()) {
        if (!required.has(category as Intl.LDMLPluralRule)) {
          problems.push(`${code}: ${base}: plural form _${category} not used by the language`);
        }
      }
    }
    for (const [key, value] of locales[code]) {
      if (value.trim() === '' && !intentionallyEmpty[code]?.includes(key)) {
        problems.push(`${code}: ${key}: empty value`);
      }
    }
  }

  // en is the reference: _one forms are skipped because a singular may drop {{count}}.
  for (const code of codes) {
    if (code === 'en') {
      continue;
    }
    for (const [key, referenceValue] of locales.en) {
      const { category } = pluralBase(key);
      const value = locales[code].get(key);
      if ((category && category !== 'other') || value === undefined) {
        continue;
      }
      const expected = placeholders(referenceValue).join(', ');
      const actual = placeholders(value).join(', ');
      if (expected !== actual) {
        problems.push(`${code}: ${key}: placeholders {${actual}} differ from en {${expected}}`);
      }
    }
  }
  return problems;
}
