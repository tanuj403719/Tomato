/*
 * Formats of the backend, copied by hand from its Pydantic schemas in app/schemas/.
 * TypeScript trusts these types without checking the real answers, so they must be changed
 * together with the backend.
 */

/** State of PostgreSQL or Redis. Same as `DependencyStatus` in app/schemas/system.py. */
export type DependencyStatus = "up" | "down";

/** Answer of `GET /health`. Same as `HealthResponse` in app/schemas/system.py. */
export interface HealthResponse {
  /** "healthy" only if every dependency is up. */
  status: "healthy" | "unhealthy";
  dependencies: {
    postgres: DependencyStatus;
    redis: DependencyStatus;
  };
}

/** One invalid field in a 422 answer, see `handle_validation_error` in the backend. */
export interface ValidationProblem {
  type: string;
  /** Path to the field, for example `["body", "delivery_location", "lat"]`. */
  loc: (string | number)[];
  msg: string;
}

/**
 * Body of every refused request. `detail` is a sentence, or a list of invalid fields if the
 * request did not have the right format.
 */
export interface ErrorResponse {
  detail: string | ValidationProblem[];
}

/** Stage of an order. Same as `OrderStatus` in app/models/enums.py. */
export type OrderStatus =
  "PLACED" | "ACCEPTED" | "READY" | "PICKED_UP" | "DELIVERED" | "CANCELLED";

/** State of the money, independent of the food. Same as `PaymentStatus` in the backend. */
export type PaymentStatus =
  "PENDING" | "SUCCEEDED" | "REFUND_PENDING" | "REFUNDED" | "REFUND_FAILED";

/** Why an order was cancelled. Same as `CancellationReason` in the backend. */
export type CancellationReason = "RESTAURANT_REJECTED" | "RESTAURANT_ACCEPTANCE_TIMEOUT";

/** Why a restaurant did not want an order. Same as `RejectionReason` in the backend. */
export type RejectionReason =
  "ITEM_UNAVAILABLE" | "KITCHEN_TOO_BUSY" | "RESTAURANT_CLOSED" | "TECHNICAL_PROBLEM";

/** State of the search for a rider. Same as `DispatchStatus` in the backend. */
export type DispatchStatus =
  | "NOT_STARTED"
  | "SEARCHING"
  | "OFFER_PENDING"
  | "ASSIGNED"
  | "FAILED"
  | "COMPLETED"
  | "CANCELLED";

/** A point on the map, in degrees. */
export interface Location {
  lat: number;
  lng: number;
}

/** An order. Same as `OrderResponse` in app/schemas/orders.py. Dates are ISO 8601 texts. */
export interface Order {
  id: string;
  status: OrderStatus;
  total: number;
  payment_status: PaymentStatus;
  dispatch_status: DispatchStatus;
  customer_id: string;
  restaurant_id: string;
  rider_id: string | null;
  delivery_address: string;
  delivery_location: Location;
  paid_at: string | null;
  /**
   * Until then the restaurant can accept a paid order, by the clock of the server. Null if the
   * order was never paid.
   */
  acceptance_deadline: string | null;
  cancelled_at: string | null;
  cancellation_reason: CancellationReason | null;
  /** What the restaurant has said, if it rejected the order. */
  rejection_reason: RejectionReason | null;
  /** When the money was given back. Null while that has not happened. */
  refunded_at: string | null;
  created_at: string;
  updated_at: string;
}

/** One page of `GET /api/orders`, newest order first. */
export interface OrderPage {
  orders: Order[];
  /** Bookmark for the next page, or null on the last one. */
  next_cursor: string | null;
}

/**
 * Body of `POST /api/orders`. There is no customer in it: the backend takes the customer from the
 * token, so nobody can order in the name of somebody else.
 */
export interface NewOrder {
  restaurant_id: string;
  delivery_address: string;
  delivery_location: Location;
  total: number;
}

/** Public details of a restaurant. Same as `RestaurantResponse` in app/schemas/demo.py. */
export interface Restaurant {
  id: string;
  name: string;
  address: string;
  latitude: number;
  longitude: number;
}

/** An actor whom the visitor may play. Also the format of a restaurant in `DemoSession`. */
export interface DemoActor {
  id: string;
  /** Short-lived token for the ordinary API. It stays in memory and is never stored. */
  token: string;
  name: string;
}

/** A customer whom the visitor may play. Same as `DemoCustomer` in app/schemas/demo.py. */
export interface DemoCustomer extends DemoActor {
  /** Where they live. Every customer has an own address, so their orders can be told apart. */
  address: string;
  location: Location;
}

/** A rider whom the visitor may play. Same as `DemoRider` in app/schemas/demo.py. */
export interface DemoRider extends DemoActor {
  /** Most orders the rider may carry at once. */
  capacity: number;
}

/** A running demonstration. Same as `DemoSessionResponse` in app/schemas/demo.py. */
export interface DemoSession {
  /** Names the session. It grants nothing: the secret is in a cookie we cannot read. */
  id: string;
  expires_in_seconds: number;
  tokens_expire_in_seconds: number;
  /** Every actor has a token of their own, which works for nobody else. */
  customers: DemoCustomer[];
  restaurants: DemoActor[];
  riders: DemoRider[];
  /** Centre of the demonstration area. */
  location: Location;
}

/** Answer of `GET /api/riders/{id}`. Same as `RiderStatusResponse` in the backend. */
export interface RiderStatus {
  id: string;
  name: string;
  capacity: number;
  /** All orders that are assigned and not delivered, counted by the backend. */
  active_orders: number;
  /** Whether the backend received a location within the last 60 seconds. */
  is_online: boolean;
  /** Last known position. It may be old. */
  location: Location | null;
  last_seen_at: string | null;
}

/** Confirmation of a stored position. Same as `RiderLocationResponse`. */
export interface RiderLocationUpdate {
  rider_id: string;
  lat: number;
  lng: number;
  /** Time according to the server. */
  recorded_at: string;
}

/** An order the rider may accept. Same as `RiderOfferResponse`. */
export interface RiderOffer {
  offer_id: string;
  order_id: string;
  offered_at: string;
  /** The offer ends at this time, by the clock of the server. */
  expires_at: string;
  restaurant: { name: string; address: string; location: Location };
}

/** Confirmation that the rider got the order. Same as `OfferAcceptanceResponse`. */
export interface OfferAcceptance {
  offer_id: string;
  order_id: string;
  rider_id: string;
  status: string;
}

/** Where a rider was. Same as `RiderLocation` in app/schemas/tracking.py. */
export interface TrackedLocation extends Location {
  recorded_at: string;
}

/** State of a tracked order. Same as `TrackingState` in app/schemas/tracking.py. */
export interface TrackingState {
  order_id: string;
  status: OrderStatus;
  payment_status: PaymentStatus;
  dispatch_status: DispatchStatus;
  cancellation_reason: CancellationReason | null;
  rider_id: string | null;
  /** Last known position. Old if `rider_online` is false. */
  rider_location: TrackedLocation | null;
  /** Null if there is no rider to follow, or if nobody knows. */
  rider_online: boolean | null;
  updated_at: string;
}
