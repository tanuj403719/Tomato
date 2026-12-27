import { useRef, useState, type SyntheticEvent } from "react";
import { isOutcomeUnknown, type ApiError } from "@/api/errors";
import { ErrorState } from "@/components/common/ErrorState";
import { LoadingState } from "@/components/common/LoadingState";
import { Notice } from "@/components/common/Notice";
import { Button } from "@/components/ui/button";
import { SelectField, TextField } from "@/components/ui/field";
import {
  createExample,
  fromBackendErrors,
  readOrderForm,
  toFormValues,
  type OrderFormErrors,
  type OrderFormValues,
} from "@/features/customer/orderFormValues";
import { readPendingOrder } from "@/features/orders/pendingOrder";
import { useCreateOrder } from "@/features/orders/useOrders";
import type { CustomerActor } from "@/features/session/actor";
import { useRestaurants } from "@/features/session/useRestaurants";
import type { Order, Restaurant } from "@/types/api";

/** Explains why an order was not placed, and what to do now. */
function CreateOrderError({ error }: { error: ApiError }) {
  if (isOutcomeUnknown(error)) {
    return (
      <Notice tone="down">
        <p className="font-medium">We do not know whether your order arrived.</p>
        <p>
          {error.message} Press the button again. It is safe: you will not get a second
          order.
        </p>
      </Notice>
    );
  }
  if (error.status === 409) {
    return (
      <Notice tone="down">
        <p className="font-medium">Your first attempt had already worked.</p>
        <p>
          You changed the form after it, so nothing was sent this time. Look for the order
          in the list of orders below. Press the button again only if you want another
          one.
        </p>
      </Notice>
    );
  }
  return (
    <Notice tone="down">
      <p className="font-medium">The order was not placed.</p>
      <p>{error.message}</p>
    </Notice>
  );
}

interface OrderFormProps {
  /** Who orders. */
  customer: CustomerActor;
  /** Called when the backend has confirmed the order. */
  onCreated: (order: Order) => void;
}

/** Form for a new order. It first loads the restaurants, because it cannot work without them. */
export function OrderForm({ customer, onCreated }: OrderFormProps) {
  const restaurants = useRestaurants();
  if (restaurants.data) {
    return (
      <LoadedOrderForm
        customer={customer}
        restaurants={restaurants.data}
        onCreated={onCreated}
      />
    );
  }
  if (restaurants.error) {
    return (
      <ErrorState
        title="The restaurants could not be loaded"
        message={restaurants.error.message}
        onRetry={() => void restaurants.refetch()}
      />
    );
  }
  return <LoadingState label="Loading restaurants" lines={5} />;
}

/** The form itself. */
function LoadedOrderForm({
  customer,
  restaurants,
  onCreated,
}: OrderFormProps & { restaurants: Restaurant[] }) {
  // An order whose answer was lost before the page was reloaded or left. Read only once: what
  // happens from now on is reported by the request itself.
  const [unanswered] = useState(() => readPendingOrder(customer));
  const [values, setValues] = useState<OrderFormValues>(() =>
    unanswered
      ? toFormValues(unanswered.order)
      : { restaurantId: restaurants[0]?.id ?? "", ...createExample(customer) },
  );
  const [errors, setErrors] = useState<OrderFormErrors>({});
  const form = useRef<HTMLFormElement>(null);
  const { mutate, isPending, error } = useCreateOrder(customer);

  /** Shows the errors and moves the focus to the first of them, so nobody has to search. */
  function showErrors(newErrors: OrderFormErrors) {
    setErrors(newErrors);
    const first = Object.keys(values).find(
      (name) => name in newErrors && newErrors[name as keyof OrderFormValues],
    );
    if (first) form.current?.querySelector<HTMLElement>(`[name="${first}"]`)?.focus();
  }

  /** Checks the form and sends the order. */
  function submit(event: SyntheticEvent) {
    event.preventDefault();
    // The button is locked meanwhile, but the Enter key could still send the form.
    if (isPending) return;
    const result = readOrderForm(values);
    showErrors(result.errors ?? {});
    if (!result.order) return;
    mutate(result.order, {
      onSuccess: onCreated,
      onError: ({ fieldErrors }) => showErrors(fromBackendErrors(fieldErrors)),
    });
  }

  /** Connects a field with its value and its error. */
  function bind(name: keyof OrderFormValues) {
    return {
      name,
      value: values[name],
      error: errors[name],
      onChange: ({ target }: { target: { value: string } }) =>
        setValues((old) => ({ ...old, [name]: target.value })),
    };
  }

  return (
    // noValidate: our own messages instead of the bubbles of the browser.
    <form ref={form} noValidate onSubmit={submit} className="space-y-5 p-5">
      {unanswered ? (
        !error && (
          <Notice tone="warning">
            <p className="font-medium">Your last order had no answer yet.</p>
            <p>
              The form contains it again. Press the button to finish it. It is safe: if it
              has already arrived, you will not get a second one.
            </p>
          </Notice>
        )
      ) : (
        <p className="rounded-md bg-muted px-4 py-3 text-sm">
          The fields contain <strong className="font-semibold">example values</strong>.
          You can order right away or change them.
        </p>
      )}
      <SelectField label="Restaurant" {...bind("restaurantId")}>
        {restaurants.map(({ id, name, address }) => (
          <option key={id} value={id}>
            {name}, {address}
          </option>
        ))}
      </SelectField>
      <TextField
        label="Delivery address"
        autoComplete="off"
        maxLength={500}
        {...bind("address")}
      />
      <div className="grid gap-5 sm:grid-cols-2">
        <TextField
          label="Latitude"
          inputMode="decimal"
          autoComplete="off"
          hint="Riders are guided to this point."
          {...bind("latitude")}
        />
        <TextField
          label="Longitude"
          inputMode="decimal"
          autoComplete="off"
          {...bind("longitude")}
        />
      </div>
      <TextField
        label="Amount in ₹"
        inputMode="decimal"
        autoComplete="off"
        className="sm:max-w-52"
        {...bind("total")}
      />
      {error && !isPending && <CreateOrderError error={error} />}
      <Button type="submit" disabled={isPending} className="w-full sm:w-auto">
        {isPending ? "Placing order…" : "Place order"}
      </Button>
    </form>
  );
}
