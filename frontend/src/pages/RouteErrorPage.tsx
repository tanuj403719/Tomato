import { ErrorState } from "@/components/common/ErrorState";
import { useDocumentTitle } from "@/hooks/useDocumentTitle";

/**
 * Shown if a component crashes while React draws it. Without it, visitors would see an empty or a
 * technical page.
 *
 * It shows no details, because they only help developers, who find them in the browser console.
 * It also uses no layout: the layout itself could be the part that crashed.
 */
export function RouteErrorPage() {
  useDocumentTitle("Error");
  return (
    <main className="mx-auto max-w-xl px-gutter py-24">
      <ErrorState
        title="This page has crashed"
        message="Something went wrong in the website itself. Loading it again usually helps."
        onRetry={() => window.location.reload()}
      />
    </main>
  );
}
