/** A building block of the backend. */
interface Component {
  name: string;
  role: string;
  description: string;
}

const COMPONENTS: Component[] = [
  {
    name: "FastAPI",
    role: "The front desk",
    description:
      "Answers every request, checks who is asking and what they may do, and keeps a connection open to each customer who follows a delivery.",
  },
  {
    name: "PostgreSQL",
    role: "The source of truth",
    description:
      "Stores orders, payments, offers and assignments. Locks make sure that an order gets one rider, even if several accept at once.",
  },
  {
    name: "Redis",
    role: "The fast lane",
    description:
      "Carries events to the workers, finds the riders near a restaurant and reports changes to everybody who is watching.",
  },
  {
    name: "Background workers",
    role: "The dispatchers",
    description:
      "Two separate programs. One passes events on, the other searches for riders, sends offers and repairs lost messages.",
  },
];

/** What happens after an order becomes ready. The order matters, so it is a numbered list. */
const DISPATCH_STEPS: string[] = [
  "PostgreSQL saves the status and an event in one transaction. Neither can exist without the other.",
  "The outbox publisher sends the event to a Redis Stream. If Redis is down, it tries again later.",
  "The dispatch worker looks for online riders near the restaurant and makes an offer.",
  "A rider accepts. The API locks the order, checks the capacity and assigns exactly one rider.",
  "Redis Pub/Sub reports the change, and the customer sees it through Server-Sent Events.",
];

/** Short explanation of the backend: its four parts, and the way of an event through them. */
export function ArchitectureOverview() {
  return (
    <section
      id="architecture"
      aria-labelledby="architecture-title"
      className="border-t bg-card"
    >
      <div className="mx-auto max-w-page px-gutter py-16 lg:py-20">
        <h2 id="architecture-title" className="text-3xl font-bold">
          How it works
        </h2>
        <dl className="mt-8 grid gap-x-8 gap-y-8 sm:grid-cols-2 lg:grid-cols-4">
          {COMPONENTS.map(({ name, role, description }) => (
            <div key={name} className="border-t-3 border-foreground pt-3">
              <dt>
                <span className="block font-display text-xl font-semibold">{name}</span>
                <span className="block text-sm text-muted-foreground">{role}</span>
              </dt>
              <dd className="mt-3 text-sm">{description}</dd>
            </div>
          ))}
        </dl>

        <div className="mt-14 grid gap-x-8 gap-y-6 lg:grid-cols-4">
          <h3 className="text-2xl font-semibold">When an order is ready</h3>
          <ol className="max-w-3xl divide-y border-y lg:col-span-3">
            {DISPATCH_STEPS.map((step, index) => (
              <li key={step} className="flex gap-5 py-3.5">
                {/* The list numbers itself for screen readers, so this one is only visual. */}
                <span
                  aria-hidden="true"
                  className="w-5 shrink-0 font-display text-xl leading-7 font-semibold text-primary"
                >
                  {index + 1}
                </span>
                <span>{step}</span>
              </li>
            ))}
          </ol>
        </div>
      </div>
    </section>
  );
}
