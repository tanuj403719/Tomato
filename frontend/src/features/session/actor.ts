import type { QueryClient } from "@tanstack/react-query";
import type { AxiosInstance } from "axios";
import { createApiClient } from "@/api/client";
import { getDemoSession } from "@/api/demo";
import { ApiError } from "@/api/errors";
import { config } from "@/config";
import type { ActorRole } from "@/types/actor";
import type { DemoSession, Location } from "@/types/api";

/** Name of the session in the store of TanStack Query. */
export const SESSION_KEY = ["demo", "session"] as const;

/** Start of the name of everything that belongs to a session, see `actorKey`. */
export const ACTOR_KEY = "actor";

/** Tokens with less time left are renewed before they are used. */
const TOKEN_MARGIN_MS = 30_000;

/** In whose name a portal acts. */
export interface Actor {
  role: ActorRole;
  id: string;
  /** Session the actor belongs to. */
  sessionId: string;
  /** Sends requests with the token of exactly this actor. */
  client: AxiosInstance;
  /**
   * Creates another client of the same actor. For somebody who wants to watch their own requests
   * without those of the pages, such as the demo scenarios.
   */
  createClient: () => AxiosInstance;
  /**
   * Returns the current token. Only for the live tracking, which cannot use `client`: Axios
   * cannot read an answer that never ends. Never store or log the result.
   *
   * @param mustRenew - Fetches a new token even if the old one looks valid.
   */
  getAccessToken: (mustRenew?: boolean) => Promise<string>;
}

/** An actor with a name, so the visitor can tell the three of a kind apart. */
export interface NamedActor extends Actor {
  name: string;
}

/** A customer with their home, to which orders go unless something else is entered. */
export interface CustomerActor extends NamedActor {
  address: string;
  location: Location;
}

/** A rider with the most orders they may carry at once. */
export interface RiderActor extends NamedActor {
  capacity: number;
}

/** Everybody whom a visitor may play, always in the same sequence. */
export interface DemoActors {
  customers: CustomerActor[];
  restaurants: NamedActor[];
  riders: RiderActor[];
}

/** Description of the session query. The provider and `createActor` must use the same one. */
export const sessionQuery = {
  queryKey: SESSION_KEY,
  queryFn: ({ signal }: { signal: AbortSignal }) => getDemoSession(signal),
};

/**
 * Builds the name of something that only one actor may see.
 *
 * The answers of all portals are in the same store. If the customer and the restaurant both used
 * the name ["orders"], one portal would show the orders of the other. With the session and the
 * actor in the name, that is impossible, and so is showing data of an earlier session.
 */
export function actorKey(actor: Actor, ...rest: unknown[]) {
  return [ACTOR_KEY, actor.sessionId, actor.role, actor.id, ...rest];
}

/**
 * Finds the description of an actor in a session.
 *
 * @returns The actor with the current token, or undefined if the session has no such actor.
 */
function findActor(session: DemoSession, role: ActorRole, id: string) {
  const candidates = {
    CUSTOMER: session.customers,
    RESTAURANT: session.restaurants,
    RIDER: session.riders,
  }[role];
  return candidates.find((candidate) => candidate.id === id);
}

/**
 * Creates the identity of a portal, with an HTTP client of its own.
 *
 * The client is tied to one actor of one session. It takes the token from the store for every
 * request and fetches a new one if the old one is about to expire. If the session has meanwhile
 * been replaced, for example in another tab, it refuses to work. It never continues silently with
 * the identity of the new session.
 *
 * @param queryClient - Store that holds the session.
 * @param session - The current session.
 * @param role - Which kind of actor.
 * @param id - Which one of the session. The three riders, for example, differ only in this.
 */
export function createActor(
  queryClient: QueryClient,
  session: DemoSession,
  role: ActorRole,
  id: string,
): Actor {
  /** Returns a token that is still valid for a while. */
  async function getAccessToken(mustRenew = false): Promise<string> {
    const state = queryClient.getQueryState<DemoSession | null>(SESSION_KEY);
    let current = state?.data;
    const validUntil =
      (state?.dataUpdatedAt ?? 0) + (current?.tokens_expire_in_seconds ?? 0) * 1000;
    if (mustRenew || Date.now() > validUntil - TOKEN_MARGIN_MS) {
      // Several requests at once share this one, because it has the same name.
      current = await queryClient.fetchQuery({ ...sessionQuery, staleTime: 0 });
    }
    const actor = current?.id === session.id && findActor(current, role, id);
    if (!actor) {
      throw new ApiError({
        kind: "http",
        status: 401,
        message: "This demo session has ended.",
      });
    }
    return actor.token;
  }

  /** Creates a client that acts in the name of this actor. */
  function createClient(): AxiosInstance {
    const client = createApiClient({
      baseUrl: config.apiBaseUrl,
      timeoutMs: config.apiTimeoutMs,
      getAccessToken: () => getAccessToken(),
    });
    // The backend no longer accepts us. Ask whether the session still exists, so the page can say
    // so.
    client.interceptors.response.use(undefined, (error: unknown) => {
      if (error instanceof ApiError && error.status === 401) {
        void queryClient.invalidateQueries({ queryKey: SESSION_KEY });
      }
      return Promise.reject(error as Error);
    });
    return client;
  }

  return {
    role,
    id,
    sessionId: session.id,
    client: createClient(),
    createClient,
    getAccessToken,
  };
}

/**
 * Creates the identities of all actors of a session.
 *
 * Every actor gets an own HTTP client with an own token. So the page of one customer cannot send
 * anything in the name of another one, even by mistake.
 */
export function createActors(queryClient: QueryClient, session: DemoSession): DemoActors {
  return {
    customers: session.customers.map(({ id, name, address, location }) => ({
      ...createActor(queryClient, session, "CUSTOMER", id),
      name,
      address,
      location,
    })),
    restaurants: session.restaurants.map(({ id, name }) => ({
      ...createActor(queryClient, session, "RESTAURANT", id),
      name,
    })),
    riders: session.riders.map(({ id, name, capacity }) => ({
      ...createActor(queryClient, session, "RIDER", id),
      name,
      capacity,
    })),
  };
}
