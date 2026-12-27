import { canChange, isActive } from "@/features/orders/orderStatus";
import { useOrders } from "@/features/orders/useOrders";
import { countOf } from "@/features/operations/operationsTexts";
import type { CustomerActor } from "@/features/session/actor";
import { ActorOption, ActorSelector } from "@/features/session/ActorSelector";

/** Says what is going on with the newest orders of a customer. */
function CustomerFacts({ customer }: { customer: CustomerActor }) {
  // The same question as in `OrderHistory`. The store answers both with one request.
  const { orders } = useOrders(customer, { poll: "while-active" });
  const active = orders?.filter(isActive).length ?? 0;
  const refunds = orders?.filter((order) => canChange(order) && !isActive(order)).length;
  return (
    <>
      <span className="block text-sm text-muted-foreground">
        {orders ? countOf(active, "active order") : "Checking"}
      </span>
      {!!refunds && (
        <span className="block text-sm font-medium">
          {countOf(refunds, "refund")} pending
        </span>
      )}
    </>
  );
}

interface CustomerSelectorProps {
  customers: CustomerActor[];
  selectedId: string;
  onSelect: (index: number) => void;
}

/** Chooses which of the three customers the visitor plays. */
export function CustomerSelector({
  customers,
  selectedId,
  onSelect,
}: CustomerSelectorProps) {
  return (
    <ActorSelector label="Customer">
      {customers.map((customer, index) => (
        <ActorOption
          key={customer.id}
          name={customer.name}
          isSelected={customer.id === selectedId}
          onSelect={() => onSelect(index)}
        >
          <CustomerFacts customer={customer} />
        </ActorOption>
      ))}
    </ActorSelector>
  );
}
