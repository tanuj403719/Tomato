import { useNavigate } from "react-router";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { customerOrderPath, customerPortal } from "@/config/portals";
import { CustomerSelector } from "@/features/customer/CustomerSelector";
import { OrderForm } from "@/features/customer/OrderForm";
import { OrderHistory } from "@/features/customer/OrderHistory";
import { useActiveDemo } from "@/features/session/DemoSessionContext";
import { useChosenActor } from "@/features/session/useChosenActor";
import { PortalLayout } from "@/layouts/PortalLayout";

/** Choice of the customer, and below it everything that this customer can see. */
function CustomerHome() {
  const navigate = useNavigate();
  const { customers } = useActiveDemo();
  const { chosen: customer, number, choose } = useChosenActor(customers, "customer");
  return (
    <div className="space-y-6">
      <CustomerSelector
        customers={customers}
        selectedId={customer.id}
        onSelect={choose}
      />
      {/* The key gives every customer an own page. Nothing that was typed or is still being sent
          for one of them can appear on the page of another. */}
      <div key={customer.id} className="space-y-6">
        <Card aria-labelledby="new-order-title">
          <CardHeader>
            <CardTitle id="new-order-title">New order</CardTitle>
          </CardHeader>
          <OrderForm
            customer={customer}
            // The next step is the payment, which is on the page of the order.
            onCreated={(order) => void navigate(customerOrderPath(order.id, number))}
          />
        </Card>
        <Card aria-labelledby="history-title">
          <CardHeader>
            <CardTitle id="history-title">Orders of {customer.name}</CardTitle>
          </CardHeader>
          <OrderHistory customer={customer} customerNumber={number} />
        </Card>
      </div>
    </div>
  );
}

/** Customer portal: a new order and all earlier ones, in one column for phones. */
export function CustomerPage() {
  return (
    <PortalLayout portal={customerPortal} guide="customer" width="narrow">
      <CustomerHome />
    </PortalLayout>
  );
}
