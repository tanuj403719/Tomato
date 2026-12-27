import { expect, test } from "vitest";
import { readConfig } from "@/config/readConfig";

test("missing and empty settings give the defaults", () => {
  const defaults = {
    apiBaseUrl: "",
    apiTimeoutMs: 10_000,
    healthPollIntervalMs: 15_000,
    riderLocationIntervalMs: 5_000,
    riderSpeedKmh: 120,
    mapTileUrl: "https://tile.openstreetmap.org/{z}/{x}/{y}.png",
    // The licence of the default map demands its name.
    mapAttribution: expect.stringContaining("OpenStreetMap") as string,
  };
  expect(readConfig({})).toEqual(defaults);
  expect(
    readConfig({
      VITE_API_BASE_URL: "",
      VITE_API_TIMEOUT_MS: " ",
      VITE_HEALTH_POLL_INTERVAL_MS: "",
      VITE_MAP_TILE_URL: " ",
      VITE_MAP_ATTRIBUTION: "",
    }),
  ).toEqual(defaults);
});

test("text is converted, and slashes at the end of the address are removed", () => {
  expect(
    readConfig({
      VITE_API_BASE_URL: "https://api.example.com//",
      VITE_API_TIMEOUT_MS: "2500",
      VITE_HEALTH_POLL_INTERVAL_MS: "5000",
      VITE_RIDER_LOCATION_INTERVAL_MS: "2000",
      VITE_RIDER_SPEED_KMH: "30",
      VITE_MAP_TILE_URL: "https://maps.example.com/{z}/{x}/{y}.png?key=public",
      VITE_MAP_ATTRIBUTION: "Example Maps",
    }),
  ).toEqual({
    apiBaseUrl: "https://api.example.com",
    apiTimeoutMs: 2500,
    healthPollIntervalMs: 5000,
    riderLocationIntervalMs: 2000,
    riderSpeedKmh: 30,
    mapTileUrl: "https://maps.example.com/{z}/{x}/{y}.png?key=public",
    mapAttribution: "Example Maps",
  });
});

test.each([
  ["VITE_API_TIMEOUT_MS", "ten"],
  ["VITE_API_TIMEOUT_MS", "0"],
  ["VITE_API_TIMEOUT_MS", "2.5"],
  ["VITE_HEALTH_POLL_INTERVAL_MS", "100"],
  ["VITE_RIDER_LOCATION_INTERVAL_MS", "50"],
  ["VITE_RIDER_SPEED_KMH", "0"],
  ["VITE_MAP_TILE_URL", "https://maps.example.com/map.png"],
  ["VITE_API_BASE_URL", "api.example.com"],
  ["VITE_API_BASE_URL", "javascript:alert(1)"],
  // All paths already begin with /api, so requests would go to /api/api/orders.
  ["VITE_API_BASE_URL", "/api"],
  ["VITE_API_BASE_URL", "https://example.com/api/"],
])("%s=%s stops with an error that names the setting", (name, value) => {
  expect(() => readConfig({ [name]: value })).toThrow(name);
});
