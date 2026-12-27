import { useQuery, useQueryClient } from "@tanstack/react-query";
import { useCallback, useEffect, useMemo, useState, type ReactNode } from "react";
import { endDemoSession, startDemoSession } from "@/api/demo";
import type { ApiError } from "@/api/errors";
import {
  ACTOR_KEY,
  createActors,
  SESSION_KEY,
  sessionQuery,
  type DemoActors,
} from "@/features/session/actor";
import {
  DemoSessionContext,
  type DemoSessionValue,
  type DemoState,
} from "@/features/session/DemoSessionContext";
import { forgetPendingOrders } from "@/features/orders/pendingOrder";
import type { DemoSession } from "@/types/api";

/** Pause between two attempts while the server cannot be reached. */
const RETRY_MS = 15_000;

/**
 * Decides when the session is read again: well before the tokens expire, and right after the
 * session has ended, so the page notices it without a click.
 */
function nextRefreshMs(session: DemoSession): number {
  const seconds = Math.min(
    session.tokens_expire_in_seconds * 0.8,
    session.expires_in_seconds + 1,
  );
  return Math.max(1000, seconds * 1000);
}

/**
 * Holds the demo session for the whole website.
 *
 * The session and its tokens are only in memory. Nothing is written to localStorage, where any
 * script on the page could read it later. After a reload, the cookie is enough to get them back.
 */
export function DemoSessionProvider({ children }: { children: ReactNode }) {
  const queryClient = useQueryClient();
  const { data, error, dataUpdatedAt, refetch } = useQuery<DemoSession | null, ApiError>({
    ...sessionQuery,
    refetchInterval: ({ state }) => {
      if (state.data) return nextRefreshMs(state.data);
      // Without a session, there is nothing to renew. Only an unreachable server is asked again.
      return state.error?.isTemporary ? RETRY_MS : false;
    },
  });

  // Undefined means "not known yet", null means "there is none".
  const sessionId = data === undefined ? undefined : (data?.id ?? null);

  // Compares with the session of the last time. Setting state while drawing is allowed for this:
  // React starts again at once, and nobody sees the state in between.
  const [last, setLast] = useState<{ id: string | null; hadAnother: boolean }>({
    id: null,
    hadAnother: false,
  });
  if (sessionId !== undefined && sessionId !== last.id) {
    setLast({ id: sessionId, hadAnother: last.id !== null });
  }

  // Forgets everything that belongs to another session, so nothing of it can be shown again.
  useEffect(() => {
    if (sessionId === undefined) return;
    forgetPendingOrders(sessionId);
    queryClient.removeQueries({
      predicate: ({ queryKey }) => queryKey[0] === ACTOR_KEY && queryKey[1] !== sessionId,
    });
  }, [queryClient, sessionId]);

  // Created once per session, not after every renewal of the tokens.
  const [actors, setActors] = useState<(DemoActors & { sessionId: string }) | null>(null);
  if (data && actors?.sessionId !== data.id) {
    setActors({ sessionId: data.id, ...createActors(queryClient, data) });
  }

  const start = useCallback(
    async (accessCode: string) => {
      const session = await startDemoSession(accessCode);
      // An older question may still be on its way, and its answer would be "no session".
      await queryClient.cancelQueries({ queryKey: SESSION_KEY });
      queryClient.setQueryData(SESSION_KEY, session);
    },
    [queryClient],
  );

  const end = useCallback(async () => {
    await endDemoSession();
    await queryClient.cancelQueries({ queryKey: SESSION_KEY });
    queryClient.setQueryData(SESSION_KEY, null);
  }, [queryClient]);

  const value = useMemo<DemoSessionValue>(() => {
    let demo: DemoState;
    if (error?.status === 404) {
      // Without demo mode, the backend does not have this address at all.
      demo = { status: "disabled" };
    } else if (data && actors) {
      // Also after a failed renewal: the session itself is still valid, and the header already
      // says that the API cannot be reached.
      demo = {
        status: "active",
        sessionId: data.id,
        endsAt: dataUpdatedAt + data.expires_in_seconds * 1000,
        location: data.location,
        customers: actors.customers,
        restaurants: actors.restaurants,
        riders: actors.riders,
        wasReplaced: last.hadAnother,
      };
    } else if (data === null) {
      demo = { status: "none", hasEnded: last.hadAnother };
    } else if (error) {
      demo = { status: "error", message: error.message, retry: () => void refetch() };
    } else {
      demo = { status: "loading" };
    }
    return { demo, start, end };
  }, [data, error, dataUpdatedAt, actors, last.hadAnother, refetch, start, end]);

  return <DemoSessionContext value={value}>{children}</DemoSessionContext>;
}
