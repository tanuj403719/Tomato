import { useEffect } from "react";

const PRODUCT_NAME = "Tomato Live";

/**
 * Sets the text of the browser tab.
 *
 * The website is a single HTML file, so the browser does not change the title by itself when
 * another page is shown.
 *
 * @param title - Name of the page. Without it, only the product name is shown.
 */
export function useDocumentTitle(title?: string): void {
  // An effect runs after React has updated the page. It is the place for changes outside of
  // React, such as the title of the document.
  useEffect(() => {
    document.title = title ? `${title} | ${PRODUCT_NAME}` : PRODUCT_NAME;
  }, [title]);
}
