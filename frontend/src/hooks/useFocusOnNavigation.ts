import { useEffect, useRef, type RefObject } from "react";
import { useLocation } from "react-router";

/**
 * Moves the keyboard focus to the content after a page change.
 *
 * With ordinary links, the browser loads a new document and starts at its top. Here, only a part
 * of the page is replaced. Without this hook, the focus would stay on the link in the old place,
 * and a screen reader would not say that anything has happened.
 *
 * @returns A ref for the `<main>` element. It needs `tabIndex={-1}` to be able to get the focus.
 */
export function useFocusOnNavigation(): RefObject<HTMLElement | null> {
  const mainRef = useRef<HTMLElement>(null);
  const { pathname } = useLocation();
  // Remembers the last address. A ref keeps its value without showing the component again.
  const previousPathname = useRef(pathname);

  useEffect(() => {
    // Nothing on the first visit: the browser is already at the top.
    if (previousPathname.current === pathname) return;
    previousPathname.current = pathname;
    // The router decides about the scroll position, for example after "Back".
    mainRef.current?.focus({ preventScroll: true });
  }, [pathname]);

  return mainRef;
}
