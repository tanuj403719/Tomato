import type { FieldError } from "@/api/errors";
import type { Location, NewOrder } from "@/types/api";

/** The content of the form. Everything is text, because that is what people type. */
export interface OrderFormValues {
  restaurantId: string;
  address: string;
  latitude: string;
  longitude: string;
  total: string;
}

/** What is wrong, for each field. Fields without a problem are missing. */
export type OrderFormErrors = Partial<Record<keyof OrderFormValues, string>>;

/** Largest amount that fits into the database column. */
const MAX_TOTAL = 99_999_999.99;

/**
 * Creates example values, so a demonstration does not begin with typing. The form says clearly
 * that they are examples.
 *
 * @param customer - Where the customer lives. Each of the three has another address.
 */
export function createExample({
  address,
  location,
}: {
  address: string;
  location: Location;
}): Omit<OrderFormValues, "restaurantId"> {
  return {
    address,
    latitude: String(location.lat),
    longitude: String(location.lng),
    total: "349.00",
  };
}

/** Writes a request back into the form, for example after a reload of the page. */
export function toFormValues(order: NewOrder): OrderFormValues {
  return {
    restaurantId: order.restaurant_id,
    address: order.delivery_address,
    latitude: String(order.delivery_location.lat),
    longitude: String(order.delivery_location.lng),
    total: order.total.toFixed(2),
  };
}

/** Reads a plain decimal number. `Number("")` would be 0, and `Number("1e3")` would be 1000. */
function parseDecimal(text: string): number | null {
  return /^-?\d+(\.\d+)?$/.test(text.trim()) ? Number(text) : null;
}

/** Checks a coordinate. */
function checkCoordinate(value: number | null, limit: number): string | undefined {
  if (value === null || Math.abs(value) > limit) {
    return `Enter a number between -${limit} and ${limit}.`;
  }
}

/** Checks the amount. */
function checkTotal(text: string, value: number | null): string | undefined {
  if (value === null || value <= 0) return "Enter an amount greater than 0.";
  if (value > MAX_TOTAL) return "This amount is too large.";
  if ((text.trim().split(".")[1] ?? "").length > 2) return "Use at most two decimals.";
}

/**
 * Checks the form with the same rules as the backend (`CreateOrderRequest`).
 *
 * This only saves the visitor a round trip. The backend checks everything again, because a request
 * need not come from this form.
 *
 * @returns The request if everything is right, otherwise the errors.
 */
export function readOrderForm(
  values: OrderFormValues,
): { order: NewOrder; errors: null } | { order: null; errors: OrderFormErrors } {
  const address = values.address.trim();
  const lat = parseDecimal(values.latitude);
  const lng = parseDecimal(values.longitude);
  const total = parseDecimal(values.total);

  const errors: OrderFormErrors = {
    restaurantId: values.restaurantId ? undefined : "Choose a restaurant.",
    address: !address
      ? "Enter the delivery address."
      : address.length > 500
        ? "Use at most 500 characters."
        : undefined,
    latitude: checkCoordinate(lat, 90),
    longitude: checkCoordinate(lng, 180),
    total: checkTotal(values.total, total),
  };
  if (
    Object.values(errors).some(Boolean) ||
    lat === null ||
    lng === null ||
    total === null
  ) {
    return { order: null, errors };
  }
  return {
    order: {
      restaurant_id: values.restaurantId,
      delivery_address: address,
      delivery_location: { lat, lng },
      total,
    },
    errors: null,
  };
}

/** Names of the fields in the backend, and where they are in the form. */
const BACKEND_FIELDS: Record<string, keyof OrderFormValues> = {
  restaurant_id: "restaurantId",
  delivery_address: "address",
  "delivery_location.lat": "latitude",
  "delivery_location.lng": "longitude",
  total: "total",
};

/** Puts the errors of a 422 answer next to the fields they are about. */
export function fromBackendErrors(fieldErrors: FieldError[]): OrderFormErrors {
  const errors: OrderFormErrors = {};
  for (const { field, message } of fieldErrors) {
    const name = BACKEND_FIELDS[field];
    if (name) errors[name] = message;
  }
  return errors;
}
