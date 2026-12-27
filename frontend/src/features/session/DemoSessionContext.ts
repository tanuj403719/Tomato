import { createContext, use } from "react";
import type { DemoActors } from "@/features/session/actor";
import type { Location } from "@/types/api";

/**
 * Everything the website can know about the demo session:
 *
 * - `loading`: the first answer is on its way.
 * - `disabled`: the server has no demo mode.
 * - `error`: the server did not answer, so nobody knows.
 * - `none`: there is no session. `hasEnded` is true if there was one before.
 * - `active`: the portals can be used.
 */
export type DemoState =
  | { status: "loading" }
  | { status: "disabled" }
  | { status: "error"; message: string; retry: () => void }
  | { status: "none"; hasEnded: boolean }
  | ActiveDemo;

/** A running session. Each actor has their own identity. They are never mixed. */
export interface ActiveDemo extends DemoActors {
  status: "active";
  sessionId: string;
  /** End of the session by the clock of this computer, in milliseconds. */
  endsAt: number;
  /** Centre of the demonstration area. */
  location: Location;
  /** True if this session took the place of another one while the page was open. */
  wasReplaced: boolean;
}

/** What the context offers. */
export interface DemoSessionValue {
  demo: DemoState;
  /** Starts a session. Rejects with an `ApiError`, for example if the code is wrong. */
  start: (accessCode: string) => Promise<void>;
  /** Ends the session. Rejects with an `ApiError` if the server was not reached. */
  end: () => Promise<void>;
}

/**
 * A context makes a value available to all components below its provider, so it need not be passed
 * through every component in between. Null means that the provider is missing.
 */
export const DemoSessionContext = createContext<DemoSessionValue | null>(null);

/** Returns the state of the demonstration, and the functions to start and end it. */
export function useDemoSession(): DemoSessionValue {
  const value = use(DemoSessionContext);
  if (!value) throw new Error("useDemoSession needs a DemoSessionProvider above it");
  return value;
}

/**
 * Returns the running session. Only for components inside `RequireDemo`, which are not shown
 * without one.
 *
 * This decides what the page looks like, not what is allowed. Anybody can change the code in
 * their own browser, so the backend checks every request again.
 */
export function useActiveDemo(): ActiveDemo {
  const { demo } = useDemoSession();
  if (demo.status !== "active") throw new Error("useActiveDemo needs a running session");
  return demo;
}
