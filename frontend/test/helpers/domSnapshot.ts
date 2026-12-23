import { prettyDOM } from '@testing-library/react';

const GENERATED_ID = /:r[0-9a-z]+:/g;
const CLOUDSCAPE_CLASS = /^(awsui_[a-z0-9-]+?)(?:_[0-9a-z]{5,}){1,3}$/;
const IDENTIFIER_ATTRIBUTES = ['id', 'for', 'aria-labelledby', 'aria-controls', 'aria-describedby', 'aria-owns'];

/**
 * A readable, stable form of the rendered DOM for golden files. Cloudscape adds attributes that
 * change on every run (analytics marks, React useId values) and class names that carry build
 * hashes; both are normalised so only a real change of structure, text or styling shows up.
 */
export function renderedDom(root: HTMLElement): string {
  const clone = root.cloneNode(true) as HTMLElement;
  // Earlier tests leave class and style on <body> (Cloudscape overlays), which must not leak in.
  for (const name of clone.getAttributeNames()) {
    clone.removeAttribute(name);
  }
  for (const element of [clone, ...clone.querySelectorAll<HTMLElement>('*')]) {
    for (const name of element.getAttributeNames()) {
      if (name.startsWith('data-analytics') || name.startsWith('data-awsui')) {
        element.removeAttribute(name);
      }
    }
    for (const name of IDENTIFIER_ATTRIBUTES) {
      const value = element.getAttribute(name);
      if (value !== null) {
        element.setAttribute(name, value.replace(GENERATED_ID, ':id:'));
      }
    }
    if (element.hasAttribute('class')) {
      const classes = element.getAttribute('class')!.split(/\s+/).filter(Boolean);
      element.setAttribute(
        'class',
        classes.map((name) => name.replace(CLOUDSCAPE_CLASS, '$1')).join(' ')
      );
    }
  }
  return prettyDOM(clone, Infinity, { highlight: false }) as string;
}
