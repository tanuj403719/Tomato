import { useSearchParams } from "react-router";

/**
 * Keeps filters in the address: /operations/orders?status=active
 *
 * So they survive a reload, other pages can link to a filtered list, and "Back" leaves the page
 * instead of undoing one filter after the other.
 *
 * @returns The current values, and a function that changes one of them. An empty value removes the
 *   filter.
 */
export function useFilterParams(): [
  URLSearchParams,
  (name: string, value: string) => void,
] {
  const [params, setParams] = useSearchParams();
  return [
    params,
    (name, value) =>
      setParams(
        (old) => {
          const changed = new URLSearchParams(old);
          if (value) changed.set(name, value);
          else changed.delete(name);
          return changed;
        },
        { replace: true },
      ),
  ];
}
