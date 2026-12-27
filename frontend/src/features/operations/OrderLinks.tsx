import { Link } from "react-router";
import { operationsOrderPath } from "@/features/operations/sections";
import { shortId } from "@/lib/format";
import type { OperationsOrder } from "@/types/operations";

/** Links to the pages of some orders, or the word "None". */
export function OrderLinks({ orders }: { orders: OperationsOrder[] }) {
  if (!orders.length) return <>None</>;
  return (
    <ul className="flex flex-wrap gap-x-3">
      {orders.map(({ id }) => (
        <li key={id}>
          <Link
            to={operationsOrderPath(id)}
            className="rounded-sm underline decoration-border-strong underline-offset-4 hover:decoration-foreground"
          >
            <span className="sr-only">Order </span>
            {shortId(id)}
          </Link>
        </li>
      ))}
    </ul>
  );
}
