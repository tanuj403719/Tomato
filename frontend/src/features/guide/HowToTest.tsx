import { ArrowRight, ChevronDown } from "lucide-react";
import { Link } from "react-router";
import { testGuides, type GuideName, type TestGuide } from "@/features/guide/guides";
import { useDemoSession } from "@/features/session/DemoSessionContext";

/**
 * Short instructions at the top of a page: what it shows, what to do, what must happen, and where to
 * go next. It is open at first, and everybody who knows the page can close it.
 *
 * Without a demo there is nothing to test yet, so the page only offers to start one.
 */
export function HowToTest({ page }: { page: GuideName }) {
  const { demo } = useDemoSession();
  if (demo.status !== "active") return null;
  const { shows, steps, result, next }: TestGuide = testGuides[page];
  return (
    <details open className="group mb-6 rounded-lg border bg-card text-sm">
      <summary className="flex cursor-pointer list-none items-center justify-between gap-4 px-5 py-3 [&::-webkit-details-marker]:hidden">
        <h2 className="text-lg font-semibold">How to test</h2>
        <ChevronDown
          aria-hidden="true"
          className="size-5 text-muted-foreground transition-transform group-open:rotate-180"
        />
      </summary>
      <div className="space-y-4 border-t px-5 py-4">
        <p>{shows}</p>
        <div className="grid gap-x-10 gap-y-4 md:grid-cols-[minmax(0,3fr)_minmax(0,2fr)]">
          <div>
            <h3 className="text-base font-semibold">Steps</h3>
            <ol className="mt-1 list-decimal space-y-1 pl-5">
              {steps.map((step) => (
                <li key={step}>{step}</li>
              ))}
            </ol>
          </div>
          <div>
            <h3 className="text-base font-semibold">Expected result</h3>
            <p className="mt-1">{result}</p>
            {next && (
              <Link
                to={next.to}
                className="mt-3 inline-flex items-center gap-1.5 rounded-sm font-medium underline decoration-border-strong underline-offset-4 hover:decoration-foreground"
              >
                Next: {next.name}
                <ArrowRight aria-hidden="true" className="size-4" />
              </Link>
            )}
          </div>
        </div>
      </div>
    </details>
  );
}
