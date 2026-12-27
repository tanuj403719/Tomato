import { expect, test } from "vitest";
import {
  createExample,
  fromBackendErrors,
  readOrderForm,
} from "@/features/customer/orderFormValues";

const VALID = {
  restaurantId: "r-1",
  ...createExample({ address: "House 1", location: { lat: 28.61, lng: 77.03 } }),
};

test("the example values are valid", () => {
  expect(readOrderForm(VALID).order).toEqual({
    restaurant_id: "r-1",
    delivery_address: VALID.address,
    delivery_location: { lat: 28.61, lng: 77.03 },
    total: 349,
  });
});

test.each([
  [
    "total",
    ["0.01", " 5 ", "99999999.99"],
    ["", "0", "-5", "1.005", "1e3", "100000000", "₹5", "1,5"],
  ],
  ["latitude", ["-90", "90", "0"], ["", "90.1", "-91", "NaN", "0x10", "."]],
  ["longitude", ["-180", "180"], ["", "180.5", "Infinity"]],
  ["address", ["x", "x".repeat(500)], ["", "  ", "x".repeat(501)]],
  ["restaurantId", ["r"], [""]],
] as const)("%s has the limits of the backend", (field, valid, invalid) => {
  for (const value of valid) {
    expect(readOrderForm({ ...VALID, [field]: value }).errors, value).toBeNull();
  }
  for (const value of invalid) {
    const { errors } = readOrderForm({ ...VALID, [field]: value });
    expect(errors?.[field], value).toEqual(expect.any(String));
  }
});

test("errors of the backend are assigned to the fields of the form", () => {
  expect(
    fromBackendErrors([
      { field: "delivery_location.lat", message: "too large" },
      { field: "something_new", message: "unknown here" },
    ]),
  ).toEqual({ latitude: "too large" });
});
