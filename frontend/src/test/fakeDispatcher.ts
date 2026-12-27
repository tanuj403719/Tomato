import { onTestFinished } from "vitest";
import { distanceMeters } from "@/features/rider/simulation/geo";
import type { FakeBackend, StoredOffer } from "@/test/fakeBackend";
import type { DemoRider, Order } from "@/types/api";
import type { OfferStatus } from "@/types/operations";

const RADIUS_METERS = 3_000;
/** A rider who was asked gets a break before the same order is offered again. */
const COOLDOWN_MS = 30_000;
/** Pause after a search without a result. */
const RETRY_MS = 5_000;

/** What the dispatcher remembers about an order. */
interface Search {
  startedAt: string;
  rounds: number;
  nextAt: number;
  finishedAt: string | null;
}

/**
 * Plays the publisher and the dispatch worker, for tests of complete scenarios.
 *
 * Its rules are those of the real worker in app/services/dispatch.py, reduced to what the scenarios
 * need: only riders who are online, near and not full, first those who were never asked, the nearest
 * first, and a new round only when no offer is open. Whether the real worker does the same is
 * checked by the end-to-end test in a browser.
 */
export class FakeDispatcher {
  /** How many riders are asked at the same time. */
  batchSize = 3;
  /** Lifetime of an offer. */
  offerSeconds = 30;
  private readonly backend: FakeBackend;
  private readonly searches = new Map<string, Search>();

  constructor(backend: FakeBackend) {
    this.backend = backend;
  }

  /** Looks once at every order that is ready, overdue or not refunded yet. */
  step() {
    this.backend.settle();
    for (const order of this.backend.orders) {
      const isReady =
        order.status === "READY" ||
        order.status === "PICKED_UP" ||
        (order.status === "CANCELLED" &&
          this.backend.mistakes.has("dispatches-cancelled"));
      if (isReady && !this.searches.has(order.id)) this.begin(order);
      const search = this.searches.get(order.id);
      if (!search) continue;
      if (order.rider_id) search.finishedAt ??= new Date().toISOString();
      else if (Date.now() >= search.nextAt) this.offer(order, search);
    }
  }

  /** What has become of an offer. */
  private statusOf(offer: StoredOffer): OfferStatus {
    if (offer.isAccepted) return "ACCEPTED";
    if (Date.parse(offer.expires_at) <= Date.now()) return "EXPIRED";
    const order = this.backend.orders.find(({ id }) => id === offer.order_id);
    return order?.rider_id ? "CANCELLED" : "PENDING";
  }

  /** Lists the offers of an order, oldest first. */
  private offersOf(order: Order): StoredOffer[] {
    return this.backend.offers.filter(({ order_id }) => order_id === order.id);
  }

  /** Straight distance of a rider from the restaurant of an order. */
  private distanceOf(rider: DemoRider, order: Order): number {
    const position = this.backend.positions.get(rider.id);
    const { location } = this.backend.restaurantOf(order);
    return position ? distanceMeters(position, location) : Infinity;
  }

  /** Whether a rider may be asked at all. */
  private isSuitable(rider: DemoRider, order: Order): boolean {
    const { mistakes } = this.backend;
    return (
      (this.backend.isOnline(rider.id) || mistakes.has("asks-offline")) &&
      (this.distanceOf(rider, order) <= RADIUS_METERS ||
        mistakes.has("ignores-distance")) &&
      (this.backend.countActive(rider.id) < rider.capacity ||
        mistakes.has("ignores-capacity"))
    );
  }

  /** Asks the next riders, unless somebody is still being asked. */
  private offer(order: Order, search: Search) {
    const offers = this.offersOf(order);
    if (offers.some((offer) => this.statusOf(offer) === "PENDING")) return;
    /** End of the last offer to a rider, or 0 if they were never asked. */
    const lastAsked = ({ id }: DemoRider) =>
      Math.max(
        0,
        ...offers
          .filter(({ rider_id }) => rider_id === id)
          .map(({ expires_at }) => Date.parse(expires_at)),
      );
    const chosen = this.backend
      .session!.riders.filter((rider) => this.isSuitable(rider, order))
      .filter((rider) => Date.now() - lastAsked(rider) >= COOLDOWN_MS)
      .sort(
        (a, b) =>
          Number(lastAsked(a) > 0) - Number(lastAsked(b) > 0) ||
          this.distanceOf(a, order) - this.distanceOf(b, order),
      )
      .slice(0, this.batchSize);
    if (!chosen.length) {
      search.nextAt = Date.now() + RETRY_MS;
      return;
    }
    search.rounds += 1;
    for (const rider of chosen) this.backend.addOffer(rider, order, this.offerSeconds);
  }

  /**
   * Begins the search for a rider. From now on the control center shows it. The values are read
   * anew for every request, as the real backend reads them from its database.
   */
  private begin(order: Order) {
    const startedAt = new Date().toISOString();
    const search: Search = { startedAt, rounds: 0, nextAt: 0, finishedAt: null };
    this.searches.set(order.id, search);
    /** Lists the offers with what has become of them. */
    const readOffers = () =>
      this.offersOf(order).map((offer) => ({
        id: offer.offer_id,
        rider_id: offer.rider_id,
        status: this.statusOf(offer),
        offered_at: offer.offered_at,
        expires_at: offer.expires_at,
        responded_at: null,
      }));
    this.backend.operations.traces.set(order.id, {
      event: {
        created_at: startedAt,
        published_at: startedAt,
        rejected_at: null,
        attempts: 1,
        last_error: null,
      },
      get search() {
        return {
          created_at: startedAt,
          offer_rounds: search.rounds,
          failures: 0,
          next_step_at: null,
          finished_at: search.finishedAt,
          last_error: null,
        };
      },
      get offers() {
        return readOffers();
      },
    });
  }
}

/** Lets a dispatcher work until the test ends. */
export function startFakeDispatcher(backend: FakeBackend): FakeDispatcher {
  const dispatcher = new FakeDispatcher(backend);
  const timer = setInterval(() => dispatcher.step(), 100);
  onTestFinished(() => clearInterval(timer));
  return dispatcher;
}
