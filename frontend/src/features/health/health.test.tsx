import { act, screen, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { ApiError } from "@/api/errors";
import { getHealth } from "@/api/health";
import { renderApp } from "@/test/renderApp";
import type { HealthResponse } from "@/types/api";

// Replaces only the request. src/api/health.test.ts tests the request itself.
vi.mock("@/api/health", () => ({ getHealth: vi.fn() }));
const getHealthMock = vi.mocked(getHealth);

const healthy: HealthResponse = {
  status: "healthy",
  dependencies: { postgres: "up", redis: "up" },
};
const redisDown: HealthResponse = {
  status: "unhealthy",
  dependencies: { postgres: "up", redis: "down" },
};
const unreachable = new ApiError({
  kind: "network",
  message: "The API is not reachable.",
});

/** Returns the state that the panel shows for one part of the backend. */
function stateOf(name: string): string | null | undefined {
  const panel = screen.getByRole("region", { name: "System status" });
  const row = within(panel).getByText(name).closest("div");
  return row?.querySelector("dd")?.textContent;
}

/** Returns all states of the panel, from top to bottom. */
function allStates() {
  return ["FastAPI", "PostgreSQL", "Redis", "Background workers"].map(stateOf);
}

// The braces matter: Vitest would call a returned function as clean-up, and mockReset() returns one.
beforeEach(() => {
  getHealthMock.mockReset();
});
afterEach(() => {
  vi.useRealTimers();
});

test("loading: says that it is checking and claims nothing", () => {
  getHealthMock.mockReturnValue(new Promise(() => {}));
  renderApp();

  expect(screen.getByRole("status")).toHaveTextContent("Checking API");
  expect(allStates()).toEqual(["Checking", "Checking", "Checking", "Not reported"]);
  expect(screen.queryByText(/last checked/i)).not.toBeInTheDocument();
});

test("healthy: shows each dependency, but says nothing about the workers", async () => {
  getHealthMock.mockResolvedValue(healthy);
  renderApp();

  expect(await screen.findByText("API online")).toBeInTheDocument();
  expect(allStates()).toEqual(["Reachable", "Up", "Up", "Not reported"]);
  expect(screen.getByText(/last checked at/i)).toBeInTheDocument();
});

test("unhealthy: the API is still reachable, and only Redis is down", async () => {
  getHealthMock.mockResolvedValue(redisDown);
  renderApp();

  expect(await screen.findByText("Redis down")).toBeInTheDocument();
  expect(allStates()).toEqual(["Reachable", "Up", "Down", "Not reported"]);
});

test.each([
  ["PostgreSQL down", { postgres: "down", redis: "up" }],
  ["Databases down", { postgres: "down", redis: "down" }],
] as const)("unhealthy: the header says %s", async (label, dependencies) => {
  getHealthMock.mockResolvedValue({ status: "unhealthy", dependencies });
  renderApp("/customer");
  expect(await screen.findByText(label)).toBeInTheDocument();
});

test("unreachable: the state of the databases is unknown, not down", async () => {
  getHealthMock.mockRejectedValue(unreachable);
  renderApp();

  expect(await screen.findByText("API unreachable")).toBeInTheDocument();
  expect(allStates()).toEqual(["Unreachable", "Unknown", "Unknown", "Not reported"]);
  expect(screen.getByText("The API is not reachable.")).toBeInTheDocument();
});

test("checks regularly, notices an outage and the recovery", async () => {
  vi.useFakeTimers();
  getHealthMock.mockResolvedValue(healthy);
  renderApp();
  await act(() => vi.advanceTimersByTimeAsync(0));
  expect(stateOf("Redis")).toBe("Up");
  // The header and the panel share one request.
  expect(getHealthMock).toHaveBeenCalledOnce();

  // One millisecond more than the interval: components hear about a result in the next timer.
  // The last good answer must not be shown as if it were still true.
  getHealthMock.mockRejectedValue(unreachable);
  await act(() => vi.advanceTimersByTimeAsync(15_001));
  expect(allStates()).toEqual(["Unreachable", "Unknown", "Unknown", "Not reported"]);
  expect(getHealthMock).toHaveBeenCalledTimes(2);

  getHealthMock.mockResolvedValue(healthy);
  await act(() => vi.advanceTimersByTimeAsync(15_001));
  expect(allStates()).toEqual(["Reachable", "Up", "Up", "Not reported"]);
  expect(getHealthMock).toHaveBeenCalledTimes(3);
});

test('"Check now" asks at once and keeps the keyboard focus', async () => {
  getHealthMock.mockResolvedValueOnce(healthy).mockResolvedValueOnce(redisDown);
  renderApp();
  await screen.findByText("Reachable");

  const button = screen.getByRole("button", { name: "Check now" });
  await userEvent.click(button);

  expect(await screen.findByText("Down")).toBeInTheDocument();
  expect(getHealthMock).toHaveBeenCalledTimes(2);
  expect(button).toHaveFocus();
});
