import { ArrowRight } from "lucide-react";
import { Link } from "react-router";
import { portals } from "@/config/portals";

/**
 * The four interfaces, one per line, like the board in a station. A whole line is one link, so
 * it is easy to hit.
 */
export function PortalBoard() {
  return (
    <section aria-labelledby="portals-title" className="surface-dark">
      <div className="mx-auto max-w-page px-gutter py-14 lg:py-16">
        <h2 id="portals-title" className="text-3xl font-bold">
          Choose an interface
        </h2>
        <p className="mt-2 max-w-2xl text-muted-foreground">
          All four belong to the same demo session. What you do as a customer, restaurant
          or rider appears in the control center a few seconds later.
        </p>
        <ul className="mt-8 divide-y border-y">
          {portals.map(({ path, name, summary, icon: Icon }) => (
            <li key={path}>
              <Link
                to={path}
                className="group grid grid-cols-[auto_1fr_auto] items-center gap-x-5 gap-y-1 py-5 transition-colors hover:bg-muted sm:px-4 md:grid-cols-[auto_18rem_1fr_auto]"
              >
                <Icon aria-hidden="true" className="size-6" strokeWidth={1.75} />
                <span className="font-display text-2xl font-semibold">{name}</span>
                <span className="col-start-2 text-muted-foreground max-md:row-start-2 md:col-start-3">
                  {summary}
                </span>
                <ArrowRight
                  aria-hidden="true"
                  className="size-5 text-muted-foreground transition-transform group-hover:translate-x-1 group-hover:text-foreground max-md:col-start-3 max-md:row-start-1"
                />
              </Link>
            </li>
          ))}
        </ul>
      </div>
    </section>
  );
}
