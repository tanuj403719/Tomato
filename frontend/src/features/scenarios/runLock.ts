/*
 * All tabs of a browser share one demo session. Two scenarios at once would steal each other's
 * riders, so only one may run, no matter in which tab.
 *
 * Browsers have a tool for exactly that: Web Locks. Whoever holds the lock may work, and everybody
 * else has to ask again later. The browser takes the lock back by itself when a tab is closed,
 * reloaded or crashes. A note in localStorage could not do that: after a crash, it would say "a
 * scenario is running" for ever.
 *
 * This keeps honest visitors out of trouble. It is no protection against an attacker, who can
 * change the code in their own browser. Whom the riders and orders belong to is checked by the
 * backend, for every request.
 */

/** Name of the lock. Demonstrations of different sessions do not disturb each other. */
function lockName(sessionId: string): string {
  return `tomato-live:scenario:${sessionId}`;
}

/** Returns the lock manager. Browsers offer it only on HTTPS and on localhost. */
function findLocks(): LockManager | undefined {
  return (navigator as { locks?: LockManager }).locks;
}

/**
 * How the browser names this tab in its list of locks. Known as soon as this tab has held a lock.
 * Every reload of the page gets a new name.
 */
let ownClientId: string | undefined;

/** Whether this browser can coordinate several tabs. */
export function canCoordinateTabs(): boolean {
  return findLocks() !== undefined;
}

/**
 * Does something while no other tab does the same.
 *
 * @param sessionId - The demo session.
 * @param work - What to do. The lock is held until its promise is settled.
 * @returns False if another tab holds the lock. Then nothing was done.
 */
export async function withRunLock(
  sessionId: string,
  work: () => Promise<void>,
): Promise<boolean> {
  const locks = findLocks();
  if (!locks) {
    await work();
    return true;
  }
  // `ifAvailable` means: do not wait in a queue. Otherwise a scenario would start by itself minutes
  // after the click.
  return locks.request(lockName(sessionId), { ifAvailable: true }, async (lock) => {
    if (!lock) return false;
    ownClientId = (await locks.query()).held?.find(
      ({ name }) => name === lockName(sessionId),
    )?.clientId;
    await work();
    return true;
  });
}

/** Whether a scenario of this demo is running in another tab of this browser. */
export async function isRunningInAnotherTab(sessionId: string): Promise<boolean> {
  const state = await findLocks()?.query();
  return !!state?.held?.some(
    ({ name, clientId }) => name === lockName(sessionId) && clientId !== ownClientId,
  );
}
