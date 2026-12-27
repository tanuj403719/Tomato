import { useSearchParams } from "react-router";
import type { NamedActor } from "@/features/session/actor";

/** What `useChosenActor` returns. */
interface ChosenActor<T> {
  /** The actor in whose name the page works. */
  chosen: T;
  /** Position in the list plus one, as in the address. */
  number: number;
  /** Changes to another actor, by position in the list. */
  choose: (index: number) => void;
}

/**
 * Remembers which of the three customers, restaurants or riders the visitor plays.
 *
 * The choice is a small number in the address, for example `/restaurant?restaurant=2`. So it
 * survives a reload, and two browser tabs can play two restaurants. There is never a token in the
 * address: the number only says which of the visitor's own actors is meant, and is worth nothing
 * without the demo session.
 *
 * @param actors - The actors of one kind, always in the same sequence.
 * @param name - Name in the address.
 */
export function useChosenActor<T extends NamedActor>(
  actors: T[],
  name: "customer" | "restaurant" | "rider",
): ChosenActor<T> {
  const [params, setParams] = useSearchParams();
  // Everybody can write anything into an address. An unknown number means the first actor.
  const wanted = Number(params.get(name) ?? 1) - 1;
  const index = actors[wanted] ? wanted : 0;
  return {
    chosen: actors[index]!,
    number: index + 1,
    choose: (next) =>
      setParams(
        (old) => {
          const changed = new URLSearchParams(old);
          changed.set(name, String(next + 1));
          return changed;
        },
        { replace: true },
      ),
  };
}
