import type { Page } from "@playwright/test";

/**
 * Lists texts that stick out of their card or box.
 *
 * The browser does not complain about that, and the page does not become wider either. So without
 * this search, only a person would notice it. Boxes that hide or scroll what is too wide are left
 * out: maps, large tables, and texts that are only for screen readers.
 *
 * @returns One line for each text, empty if everything fits.
 */
export function findTextOutsideItsBox(page: Page): Promise<string[]> {
  return page.evaluate(() => {
    /** Tells whether a visitor sees where this element ends. */
    const hasVisibleEdge = (element: Element, style: CSSStyleDeclaration) =>
      parseFloat(style.borderLeftWidth) > 0 ||
      parseFloat(style.borderRightWidth) > 0 ||
      style.backgroundColor !== "rgba(0, 0, 0, 0)" ||
      element.tagName === "MAIN";

    const found = new Set<string>();
    const texts = document.createTreeWalker(document.body, NodeFilter.SHOW_TEXT);
    while (texts.nextNode()) {
      const text = texts.currentNode.textContent!.trim();
      const range = document.createRange();
      range.selectNodeContents(texts.currentNode);
      const inner = range.getBoundingClientRect();
      if (!text || inner.width === 0) continue;

      // From the text outwards, until one of its boxes is too small or hides the rest.
      let box = texts.currentNode.parentElement;
      for (; box; box = box.parentElement) {
        const style = getComputedStyle(box);
        if (style.overflowX !== "visible") break;
        const outer = box.getBoundingClientRect();
        // One pixel more or less is only rounding.
        const isOutside = inner.right > outer.right + 1 || inner.left < outer.left - 1;
        if (isOutside && hasVisibleEdge(box, style)) {
          found.add(
            `"${text.slice(0, 40)}" in <${box.tagName} class="${box.className}">`,
          );
          break;
        }
      }
    }
    return [...found];
  });
}
