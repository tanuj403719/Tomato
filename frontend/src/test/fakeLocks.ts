import { onTestFinished } from "vitest";

/** A lock that somebody holds. */
interface HeldLock {
  name: string;
  clientId: string;
}

/**
 * Web Locks for tests, because jsdom has none. All tabs of the "browser" share the list of locks,
 * and every tab sees it through a manager of its own.
 */
export class FakeLocks {
  private held: HeldLock[] = [];

  /** Returns the manager of a tab. Only the parts that our code uses. */
  forTab(clientId: string) {
    return {
      /** Runs the callback with the lock, or with null if somebody else has it. */
      request: async <T>(
        name: string,
        _options: { ifAvailable: true },
        callback: (lock: { name: string } | null) => Promise<T>,
      ): Promise<T> => {
        if (this.held.some((lock) => lock.name === name)) return callback(null);
        const lock = { name, clientId };
        this.held.push(lock);
        try {
          return await callback({ name });
        } finally {
          this.held = this.held.filter((other) => other !== lock);
        }
      },
      /** Lists all locks of the browser. */
      query: () => Promise.resolve({ held: [...this.held], pending: [] }),
    };
  }
}

/** Gives this "browser" Web Locks until the test ends. The page itself is the tab "this-tab". */
export function installFakeLocks(): FakeLocks {
  const locks = new FakeLocks();
  Object.defineProperty(navigator, "locks", {
    configurable: true,
    value: locks.forTab("this-tab"),
  });
  onTestFinished(() => {
    Reflect.deleteProperty(navigator, "locks");
  });
  return locks;
}
