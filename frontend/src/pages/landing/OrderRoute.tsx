import { cn } from "cn";

/** One stop on the way of an order. */
interface Stop {
  title: string;
  /** Who moves the order to this stop. */
  actor: string;
  /** The value that the backend stores. */
  value: string;
  /** True if the way to the NEXT stop is a search that can take several rounds. */
  isSearchNext?: boolean;
}

/**
 * The real lifecycle of an order. Paid and assigned are not order statuses in the backend: they
 * come from `payment_status` and `dispatch_status`, which change independently.
 */
const STOPS: Stop[] = [
  { title: "Placed", actor: "Customer", value: "PLACED" },
  { title: "Paid", actor: "Payment provider", value: "SUCCEEDED" },
  { title: "Accepted", actor: "Restaurant", value: "ACCEPTED" },
  { title: "Ready", actor: "Restaurant", value: "READY", isSearchNext: true },
  { title: "Assigned", actor: "Rider, by accepting", value: "ASSIGNED" },
  { title: "Picked up", actor: "Rider", value: "PICKED_UP" },
  { title: "Delivered", actor: "Rider", value: "DELIVERED" },
];

/**
 * The way of an order, drawn like a line on a transit map: from left to right on large screens,
 * from top to bottom on small ones. The dashed part is the search for a rider.
 */
export function OrderRoute() {
  return (
    <section
      aria-labelledby="route-title"
      className="mx-auto max-w-page px-gutter py-16 lg:py-20"
    >
      <h2 id="route-title" className="text-3xl font-bold">
        From placed to delivered
      </h2>
      <p className="mt-2 max-w-2xl text-muted-foreground">
        Four parties move an order forward, each at its own stops. On the dashed part, the
        dispatch worker asks nearby riders until one accepts.
      </p>
      <ol className="mt-10 grid lg:grid-cols-7">
        {STOPS.map(({ title, actor, value, isSearchNext }, index) => (
          <li
            key={value}
            className="relative pb-8 pl-10 last:pb-0 lg:pt-10 lg:pr-4 lg:pb-0 lg:pl-0"
          >
            {index < STOPS.length - 1 && (
              // The line to the next stop. An empty box with one thick border can be dashed.
              <span
                aria-hidden="true"
                className={cn(
                  "absolute top-3 bottom-[-0.75rem] left-[0.5625rem] border-l-6 border-primary",
                  "lg:top-[0.5625rem] lg:right-0 lg:bottom-auto lg:left-0 lg:w-full lg:border-t-6 lg:border-l-0",
                  isSearchNext && "border-dashed",
                )}
              />
            )}
            <span
              aria-hidden="true"
              className="absolute top-0 left-0 size-6 rounded-full border-4 border-foreground bg-card"
            />
            <h3 className="text-xl leading-6 font-semibold">{title}</h3>
            <p className="text-sm">{actor}</p>
            <p className="font-mono text-[0.8125rem] text-muted-foreground">{value}</p>
          </li>
        ))}
      </ol>
    </section>
  );
}
