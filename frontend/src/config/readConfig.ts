/** Names and values of settings. Vite also adds a few of its own that are true or false. */
export type EnvironmentVariables = Record<string, string | boolean | undefined>;

/** Settings of the application, checked and converted to the right types. */
export interface AppConfig {
  /** Start of every backend address. Empty means "the same address as this website". */
  apiBaseUrl: string;
  /** Longest time a request may take, in milliseconds. */
  apiTimeoutMs: number;
  /** Time between two health checks, in milliseconds. */
  healthPollIntervalMs: number;
  /** Pause between two simulated positions of a rider, in milliseconds. */
  riderLocationIntervalMs: number;
  /** Speed of a simulated rider, in kilometres per hour. */
  riderSpeedKmh: number;
  /** Address of the map images, with the placeholders {z}, {x} and {y}. */
  mapTileUrl: string;
  /** Who made the map. It is shown on every map, because the licence demands it. */
  mapAttribution: string;
}

/** Free map images of the OpenStreetMap project. Its rules: https://operations.osmfoundation.org/policies/tiles/ */
const DEFAULT_TILE_URL = "https://tile.openstreetmap.org/{z}/{x}/{y}.png";
const DEFAULT_ATTRIBUTION =
  '© <a href="https://www.openstreetmap.org/copyright">OpenStreetMap</a> contributors';

/**
 * Reads a whole number from a text setting.
 *
 * Environment variables are always text, so "10000" must be converted. A missing or empty
 * value gives the default. A wrong one stops with an error that names the variable, because a
 * silent default would hide the typing mistake.
 *
 * @param env - All environment variables.
 * @param name - Name of the variable.
 * @param fallback - Value to use when the variable is not set.
 * @param minimum - Smallest allowed value.
 * @returns The number.
 * @throws Error if the value is not a whole number or is too small.
 */
function readInteger(
  env: EnvironmentVariables,
  name: string,
  fallback: number,
  minimum: number,
): number {
  const text = String(env[name] ?? "").trim();
  if (text === "") return fallback;
  const value = Number(text);
  if (!Number.isInteger(value) || value < minimum) {
    throw new Error(
      `${name} must be a whole number of at least ${minimum}, but is "${text}"`,
    );
  }
  return value;
}

/**
 * Reads the address of the backend.
 *
 * @param env - All environment variables.
 * @returns The address without a slash at the end, or an empty text for "same address".
 * @throws Error if it is neither empty nor an http(s) address, or if it ends with /api. The
 *   paths in our code already contain /api, so requests would go to /api/api/orders.
 */
function readBaseUrl(env: EnvironmentVariables): string {
  const name = "VITE_API_BASE_URL";
  const url = String(env[name] ?? "")
    .trim()
    .replace(/\/+$/, "");
  if (url === "") return "";
  if (url.endsWith("/api")) {
    throw new Error(
      `${name} must not end with /api: the paths in the code already contain it`,
    );
  }
  if (!/^https?:\/\/[^/]/.test(url)) {
    throw new Error(
      `${name} must be empty or start with http:// or https://, but is "${url}"`,
    );
  }
  return url;
}

/**
 * Reads the address of the map images.
 *
 * @param env - All environment variables.
 * @throws Error if a placeholder is missing. Every image would then show the same place.
 */
function readTileUrl(env: EnvironmentVariables): string {
  const name = "VITE_MAP_TILE_URL";
  const url = String(env[name] ?? "").trim() || DEFAULT_TILE_URL;
  if (
    !/^(https?:\/\/|\/)/.test(url) ||
    !["{z}", "{x}", "{y}"].every((p) => url.includes(p))
  ) {
    throw new Error(`${name} must be an address with {z}, {x} and {y}, but is "${url}"`);
  }
  return url;
}

/**
 * Turns environment variables into the settings of the application.
 *
 * It receives the variables instead of reading them itself. That makes it easy to test, and
 * vite.config.ts can use it too: a wrong value then stops the build, instead of showing an
 * empty page to visitors.
 *
 * @param env - Environment variables, for example `import.meta.env`.
 * @returns Checked settings.
 * @throws Error if a value is not valid.
 */
export function readConfig(env: EnvironmentVariables): AppConfig {
  return {
    apiBaseUrl: readBaseUrl(env),
    apiTimeoutMs: readInteger(env, "VITE_API_TIMEOUT_MS", 10_000, 1),
    // Every check costs the backend a query to PostgreSQL and one to Redis, and every open
    // browser tab repeats it. The minimum stops a typing mistake from flooding the backend.
    healthPollIntervalMs: readInteger(env, "VITE_HEALTH_POLL_INTERVAL_MS", 15_000, 5_000),
    // The task asks for 5 seconds. After 60 seconds without a position, the backend considers
    // a rider offline.
    riderLocationIntervalMs: readInteger(
      env,
      "VITE_RIDER_LOCATION_INTERVAL_MS",
      5_000,
      1_000,
    ),
    // Much faster than a real rider, so nobody has to wait ten minutes for a delivery.
    riderSpeedKmh: readInteger(env, "VITE_RIDER_SPEED_KMH", 120, 1),
    mapTileUrl: readTileUrl(env),
    mapAttribution: String(env.VITE_MAP_ATTRIBUTION ?? "").trim() || DEFAULT_ATTRIBUTION,
  };
}
