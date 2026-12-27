/** Id of the `<main>` element in every layout. */
export const MAIN_ID = "content";

/**
 * First link of every page, visible only when it has the keyboard focus. It jumps over the
 * navigation, so nobody has to press Tab ten times on every page.
 */
export function SkipLink() {
  return (
    <a
      href={`#${MAIN_ID}`}
      className="sr-only z-50 rounded-md bg-card px-4 py-2 font-medium shadow-overlay focus:not-sr-only focus:fixed focus:top-3 focus:left-3"
    >
      Skip to content
    </a>
  );
}
