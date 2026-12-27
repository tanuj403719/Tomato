import { Ban, PackageCheck, type LucideIcon } from "lucide-react";
import { useState, type ReactNode } from "react";
import { useSearchParams } from "react-router";
import type { ApiError } from "@/api/errors";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorState } from "@/components/common/ErrorState";
import { LoadingState } from "@/components/common/LoadingState";
import { Notice } from "@/components/common/Notice";
import type { StatusTone } from "@/components/common/StatusIndicator";
import { Button } from "@/components/ui/button";
import { Card } from "@/components/ui/card";
import { restaurantPortal } from "@/config/portals";
import { useOrders } from "@/features/orders/useOrders";
import { BOARD_SECTIONS, BOARD_STATUSES } from "@/features/restaurant/board";
import { OrderTicket } from "@/features/restaurant/OrderTicket";
import { RestaurantSelector } from "@/features/restaurant/RestaurantSelector";
import type { Actor } from "@/features/session/actor";
import { useActiveDemo } from "@/features/session/DemoSessionContext";
import { useChosenActor } from "@/features/session/useChosenActor";
import { useNow } from "@/hooks/useNow";
import { PortalLayout } from "@/layouts/PortalLayout";
import { shortId } from "@/lib/format";
import type { Order, OrderStatus } from "@/types/api";

/** Result of the last action, shown above the board. */
interface Message {
  tone: StatusTone;
  text: string;
}

/** What an order list passes on to its tickets. */
interface TicketActions {
  /** In whose name the buttons work. */
  restaurant: Actor;
  onChanged: (order: Order) => void;
  onRefused: (error: ApiError, orderId: string) => void;
}

/** Orders side by side, as many as fit. */
function TicketList({ orders, ...actions }: { orders: Order[] } & TicketActions) {
  const now = useNow();
  return (
    <ul className="grid gap-3 sm:grid-cols-[repeat(auto-fill,minmax(17rem,1fr))]">
      {orders.map((order) => (
        <li key={order.id}>
          <OrderTicket order={order} now={now} {...actions} />
        </li>
      ))}
    </ul>
  );
}

/** Frame of one part of the board: title, number of orders, and the orders. */
function Section({
  id,
  title,
  count,
  emptyText,
  orders,
  aside,
  ...actions
}: {
  id: string;
  title: string;
  /** Number of orders as text, for example "20+" if there may be more. */
  count: string;
  /** Shown while there is no such order. */
  emptyText: string;
  orders: Order[];
  /** What comes below the orders. */
  aside?: ReactNode;
} & TicketActions) {
  return (
    <section aria-labelledby={id}>
      <h3
        id={id}
        className="mb-3 flex items-baseline justify-between gap-3 border-b-2 border-foreground pb-1.5 text-lg font-semibold"
      >
        {title} <span className="tabular-nums">{count}</span>
      </h3>
      {orders.length === 0 ? (
        <p className="text-sm text-muted-foreground">{emptyText}</p>
      ) : (
        <TicketList orders={orders} {...actions} />
      )}
      {aside}
    </section>
  );
}

/** Newest cancelled orders on the board. All of them have a page of their own. */
const NEWEST_CANCELLED = 3;

/**
 * The newest orders that were rejected or not accepted in time. Without this part, an order whose
 * time is over would silently disappear from the board.
 */
function CancelledSection({
  onShowAll,
  ...actions
}: { onShowAll: () => void } & TicketActions) {
  const { orders, error, hasNextPage } = useOrders(actions.restaurant, {
    statuses: ["CANCELLED"],
    poll: "always",
  });
  const count = orders ? `${orders.length}${hasNextPage ? "+" : ""}` : "–";
  return (
    <Section
      id="section-cancelled"
      title="Cancelled and rejected"
      count={count}
      emptyText={
        orders
          ? "Orders that you reject or do not accept in time appear here."
          : (error?.message ?? "Loading…")
      }
      orders={orders?.slice(0, NEWEST_CANCELLED) ?? []}
      aside={
        (orders?.length ?? 0) > NEWEST_CANCELLED && (
          <Button variant="outline" size="sm" className="mt-3" onClick={onShowAll}>
            Show all cancelled orders
          </Button>
        )
      }
      {...actions}
    />
  );
}

/** All orders that are not finished, sorted into their sections. */
function Board({
  show,
  onShowCancelled,
  ...actions
}: { show: string | null; onShowCancelled: () => void } & TicketActions) {
  const { orders, error, refetch, hasNextPage, fetchNextPage, isFetchingNextPage } =
    useOrders(actions.restaurant, { statuses: BOARD_STATUSES, poll: "always" });

  if (!orders) {
    return (
      <Card>
        {error ? (
          <ErrorState
            title="The orders could not be loaded"
            message={error.message}
            onRetry={() => void refetch()}
          />
        ) : (
          <LoadingState label="Loading orders" lines={5} />
        )}
      </Card>
    );
  }
  const sections = BOARD_SECTIONS.filter(({ key }) => show === null || key === show);
  // The list is sorted from new to old, but whoever waits longest comes first in a kitchen.
  const oldestFirst = orders.toReversed();
  return (
    <div className="space-y-6">
      {error && (
        <Notice tone="warning">These orders may be out of date. {error.message}</Notice>
      )}
      <div className={show === null ? "grid gap-x-6 gap-y-10 lg:grid-cols-3" : ""}>
        {sections.map(({ key, title, emptyText, includes }) => {
          const included = oldestFirst.filter(includes);
          return (
            <Section
              key={key}
              id={`section-${key}`}
              title={title}
              // Not all orders may be loaded yet. Then the number is only a minimum.
              count={`${included.length}${hasNextPage ? "+" : ""}`}
              emptyText={emptyText}
              orders={included}
              {...actions}
            />
          );
        })}
        {show === null && <CancelledSection onShowAll={onShowCancelled} {...actions} />}
      </div>
      {hasNextPage && (
        <Notice tone="warning">
          <p>There are older orders that are not shown yet.</p>
          <Button
            variant="outline"
            size="sm"
            disabled={isFetchingNextPage}
            onClick={() => void fetchNextPage()}
          >
            {isFetchingNextPage ? "Loading…" : "Load older orders"}
          </Button>
        </Notice>
      )}
    </div>
  );
}

/** A list of orders for which the restaurant has nothing to do any more. */
interface Archive {
  /** Name in the address. */
  key: string;
  label: string;
  statuses: readonly OrderStatus[];
  /** Delivered orders never change. A cancelled one can still wait for its refund. */
  poll: "always" | "never";
  icon: LucideIcon;
  emptyText: string;
}

/** Delivered and cancelled orders. */
const ARCHIVES: Archive[] = [
  {
    key: "delivered",
    label: "Delivered",
    statuses: ["DELIVERED"],
    poll: "never",
    icon: PackageCheck,
    emptyText: "An order appears here when its rider has brought it to the customer.",
  },
  {
    key: "cancelled",
    label: "Cancelled and rejected",
    statuses: ["CANCELLED"],
    poll: "always",
    icon: Ban,
    emptyText: "Orders that you reject or do not accept in time appear here.",
  },
];

/** Finished orders, page by page. */
function ArchivedOrders({
  archive: { label, statuses, poll, icon, emptyText },
  ...actions
}: { archive: Archive } & TicketActions) {
  const { orders, error, refetch, hasNextPage, fetchNextPage, isFetchingNextPage } =
    useOrders(actions.restaurant, { statuses, poll });
  const name = label.toLowerCase();

  if (!orders) {
    return (
      <Card>
        {error ? (
          <ErrorState
            title={`The ${name} orders could not be loaded`}
            message={error.message}
            onRetry={() => void refetch()}
          />
        ) : (
          <LoadingState label={`Loading ${name} orders`} />
        )}
      </Card>
    );
  }
  if (orders.length === 0) {
    return (
      <Card>
        <EmptyState icon={icon} title={`No ${name} orders yet`}>
          {emptyText}
        </EmptyState>
      </Card>
    );
  }
  return (
    <div className="space-y-4">
      <TicketList orders={orders} {...actions} />
      {hasNextPage && (
        <Button
          variant="outline"
          size="sm"
          disabled={isFetchingNextPage}
          onClick={() => void fetchNextPage()}
        >
          {isFetchingNextPage ? "Loading…" : "Load older orders"}
        </Button>
      )}
    </div>
  );
}

/** The filters above the board. `null` shows all active orders. */
const FILTERS: { key: string | null; label: string }[] = [
  { key: null, label: "All active" },
  ...BOARD_SECTIONS.map(({ key, title }) => ({ key, label: title })),
  ...ARCHIVES,
];

/** Describes a change that the backend has confirmed. */
function describeChange({ id, status }: Order): string {
  switch (status) {
    case "READY":
      return `Order ${shortId(id)} is ready. The search for a rider begins.`;
    case "CANCELLED":
      return `Order ${shortId(id)} is rejected. The customer gets the money back.`;
    default:
      return `Order ${shortId(id)} is accepted.`;
  }
}

/** The filter, the result of the last action and the orders of one restaurant. */
function OrderBoard({ restaurant }: { restaurant: Actor }) {
  // The filter is part of the address, so it survives a reload.
  const [params, setParams] = useSearchParams();
  const wanted = params.get("show");
  const show = FILTERS.some(({ key }) => key === wanted) ? wanted : null;
  const archive = ARCHIVES.find(({ key }) => key === show);
  const [message, setMessage] = useState<Message | null>(null);

  /** Changes only the filter. The chosen restaurant stays in the address. */
  function setShow(key: string | null) {
    setParams(
      (old) => {
        const changed = new URLSearchParams(old);
        if (key) changed.set("show", key);
        else changed.delete("show");
        return changed;
      },
      { replace: true },
    );
  }

  const actions: TicketActions = {
    restaurant,
    onChanged: (order) => setMessage({ tone: "ok", text: describeChange(order) }),
    onRefused: (error, orderId) =>
      setMessage({
        tone: "down",
        text:
          error.status === 409
            ? `Order ${shortId(orderId)} was not changed: ${error.message}. The board now shows its current state.`
            : `Order ${shortId(orderId)} was not changed. ${error.message}`,
      }),
  };

  return (
    <>
      <div role="group" aria-label="Filter orders" className="mb-6 flex flex-wrap gap-2">
        {FILTERS.map(({ key, label }) => (
          <Button
            key={label}
            size="sm"
            variant="outline"
            aria-pressed={key === show}
            className="aria-pressed:border-foreground aria-pressed:bg-foreground aria-pressed:text-background"
            onClick={() => setShow(key)}
          >
            {label}
          </Button>
        ))}
      </div>
      {message && (
        <Notice tone={message.tone} className="mb-6">
          {message.text}
        </Notice>
      )}
      <h2 className="sr-only">Orders</h2>
      {archive ? (
        <ArchivedOrders key={archive.key} archive={archive} {...actions} />
      ) : (
        <Board show={show} onShowCancelled={() => setShow("cancelled")} {...actions} />
      )}
    </>
  );
}

/** Choice of the restaurant, and below it the board of this one only. */
function RestaurantKitchen() {
  const { restaurants } = useActiveDemo();
  const { chosen: restaurant, choose } = useChosenActor(restaurants, "restaurant");
  return (
    <div className="space-y-8">
      <RestaurantSelector
        restaurants={restaurants}
        selectedId={restaurant.id}
        onSelect={choose}
      />
      {/* The key gives every restaurant an own board. No message, open question or running request
          of one of them can appear on the board of another. */}
      <OrderBoard key={restaurant.id} restaurant={restaurant} />
    </div>
  );
}

/** Restaurant portal: which orders exist, and what to do next. */
export function RestaurantPage() {
  return (
    <PortalLayout portal={restaurantPortal} guide="restaurant" width="wide">
      <RestaurantKitchen />
    </PortalLayout>
  );
}
