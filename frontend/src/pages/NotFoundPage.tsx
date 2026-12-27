import { Link, useLocation } from "react-router";
import { PageHeader } from "@/components/common/PageHeader";
import { Button } from "@/components/ui/button";

/** Shown for every address that does not exist. */
export function NotFoundPage() {
  const { pathname } = useLocation();
  return (
    <div className="mx-auto max-w-3xl px-gutter py-16 md:py-24">
      <PageHeader
        title="Page not found"
        description="This address does not belong to Tomato Live. It may be misspelled."
      />
      <p className="mt-4 font-mono text-sm break-all text-muted-foreground">{pathname}</p>
      <Button asChild className="mt-8">
        <Link to="/">Go to the home page</Link>
      </Button>
    </div>
  );
}
