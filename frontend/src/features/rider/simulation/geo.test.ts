import { expect, test } from "vitest";
import {
  distanceMeters,
  moveTowards,
  pointAt,
  startPosition,
  toValidLocation,
} from "@/features/rider/simulation/geo";

const RESTAURANT = { lat: 28.6139, lng: 77.209 };

test("a position stays within the limits of the backend", () => {
  expect(toValidLocation({ lat: 95, lng: 10 }).lat).toBeLessThanOrEqual(85.05112878);
  expect(toValidLocation({ lat: -95, lng: 10 }).lat).toBeGreaterThanOrEqual(-85.05112878);
  // Beyond the date line, the world continues on the other side.
  expect(toValidLocation({ lat: 0, lng: 181 }).lng).toBe(-179);
  expect(toValidLocation({ lat: 0, lng: -181 }).lng).toBe(179);
  expect(toValidLocation({ lat: 1.23456789, lng: 2 }).lat).toBe(1.234568);
});

test("distances agree with a known one", () => {
  // Connaught Place to India Gate in New Delhi: about 2.3 kilometres.
  const distance = distanceMeters(
    { lat: 28.6315, lng: 77.2167 },
    { lat: 28.6129, lng: 77.2295 },
  );
  expect(distance).toBeGreaterThan(2_250);
  expect(distance).toBeLessThan(2_500);
});

test("a rider moves the given distance, and never beyond the target", () => {
  const target = { lat: 28.6239, lng: 77.219 };
  const next = moveTowards(RESTAURANT, target, 100);
  expect(distanceMeters(RESTAURANT, next)).toBeCloseTo(100, 0);
  expect(distanceMeters(next, target)).toBeCloseTo(
    distanceMeters(RESTAURANT, target) - 100,
    0,
  );
  expect(moveTowards(RESTAURANT, target, 100_000)).toEqual(target);
  expect(moveTowards(target, target, 0)).toEqual(target);
});

test("the three riders start at different places near the restaurant", () => {
  const starts = [0, 1, 2].map((index) => startPosition(RESTAURANT, index));
  expect(new Set(starts.map((start) => JSON.stringify(start))).size).toBe(3);
  for (const start of starts) {
    const distance = distanceMeters(RESTAURANT, start);
    expect(distance).toBeGreaterThan(300);
    // The backend looks for riders within a few kilometres.
    expect(distance).toBeLessThan(1_100);
  }
});

test("a point in a direction is as far away as wanted", () => {
  const north = pointAt(RESTAURANT, 0, 1_000);
  const east = pointAt(RESTAURANT, 90, 1_000);
  expect(north.lat).toBeGreaterThan(RESTAURANT.lat);
  expect(north.lng).toBeCloseTo(RESTAURANT.lng, 6);
  expect(east.lng).toBeGreaterThan(RESTAURANT.lng);
  expect(east.lat).toBeCloseTo(RESTAURANT.lat, 6);
  // Dispatch compares distances with a limit, so a wrong direction or unit would matter.
  for (const bearing of [0, 20, 90, 140, 260]) {
    for (const meters of [390, 1_500, 4_000]) {
      const distance = distanceMeters(RESTAURANT, pointAt(RESTAURANT, bearing, meters));
      expect(Math.abs(distance - meters)).toBeLessThan(meters * 0.005);
    }
  }
});
