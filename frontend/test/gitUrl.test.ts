import { describe, expect, it } from 'vitest';

import { canonicalizeGitUrl, deriveSpaceNameFromGitUrl } from '../src/pages/CreateSpace';

describe('deriveSpaceNameFromGitUrl', () => {
  it.each([
    ['https://github.com/acme/widgets.git', 'widgets'],
    ['https://github.com/acme/widgets', 'widgets'],
    ['https://github.com/acme/widgets/', 'widgets'],
    ['git@github.com:acme/widgets.git', 'widgets'],
    ['ssh://git@github.com/acme/widgets.git', 'widgets'],
    ['https://user:secret@github.com/acme/Widgets.git', 'widgets'],
    ['https://github.com/acme/widgets.git?ref=main', 'widgets'],
    ['https://github.com/acme/my_cool.repo.git', 'my-cool-repo'],
    ['https://github.com/acme/.gitignore', 'gitignore'],
    ['  https://github.com/acme/widgets.git  ', 'widgets'],
    ['', ''],
    ['   ', ''],
    ['https://github.com/', ''],
  ])('derives a name from %j', (url, expected) => {
    expect(deriveSpaceNameFromGitUrl(url)).toBe(expected);
  });

  it('limits the slug to 54 characters', () => {
    const url = `https://github.com/acme/${'a'.repeat(80)}.git`;
    expect(deriveSpaceNameFromGitUrl(url)).toBe('a'.repeat(54));
  });
});

describe('canonicalizeGitUrl', () => {
  it.each([
    ['https://github.com/acme/widgets.git', 'github.com/acme/widgets'],
    ['https://GitHub.com/Acme/Widgets/', 'github.com/acme/widgets'],
    ['git@github.com:acme/widgets.git', 'github.com/acme/widgets'],
    ['github.com:acme/widgets', 'github.com/acme/widgets'],
    ['ssh://git@github.com/acme/widgets.git', 'github.com/acme/widgets'],
    ['https://user:secret@github.com/acme/widgets.git', 'github.com/acme/widgets'],
    ['https://token@github.com/acme/widgets', 'github.com/acme/widgets'],
    ['https://github.com/acme/widgets.git?ref=main', 'github.com/acme/widgets'],
    ['  https://github.com/acme/widgets.git  ', 'github.com/acme/widgets'],
    ['https://github.com:8443/acme/widgets.git', 'github.com/acme/widgets'],
    ['', ''],
    ['not a url', ''],
    ['https://github.com/', ''],
    ['https://', ''],
  ])('canonicalizes %j', (url, expected) => {
    expect(canonicalizeGitUrl(url)).toBe(expected);
  });

  it('treats equivalent forms as equal', () => {
    expect(canonicalizeGitUrl('git@github.com:acme/widgets.git')).toBe(
      canonicalizeGitUrl('https://user:pw@GITHUB.com/acme/widgets/')
    );
  });
});
