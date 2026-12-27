import { act, screen, waitFor, within } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { afterEach, beforeEach, expect, test, vi } from "vitest";
import { startFakeBackend, type FakeBackend } from "@/test/fakeBackend";
import { renderApp } from "@/test/renderApp";

let backend: FakeBackend;

beforeEach(() => {
  backend = startFakeBackend();
});

afterEach(() => {
  vi.useRealTimers();
});

/** Starts the demonstration with one click. */
async function startDemo() {
  await userEvent.click(await screen.findByRole("button", { name: "Start demo" }));
}

test("a visitor starts a demo on the landing page and continues to a portal", async () => {
  const router = renderApp();
  await startDemo();

  await userEvent.click(
    await screen.findByRole("link", { name: "Open Customer Portal" }),
  );

  expect(router.state.location.pathname).toBe("/customer");
  expect(await screen.findByRole("button", { name: "Place order" })).toBeInTheDocument();
  expect(screen.getByText(/^Demo ends in (2 h 0|1 h 59) min$/)).toBeInTheDocument();
});

test("no token is stored or put into the address, and no code is asked for", async () => {
  const router = renderApp("/customer");
  await startDemo();
  await screen.findByRole("button", { name: "Place order" });

  expect(localStorage).toHaveLength(0);
  expect(sessionStorage).toHaveLength(0);
  expect(router.state.location.search).toBe("");
  for (const { path } of backend.requests) {
    expect(path).not.toMatch(/token/);
  }
  const [started] = backend.received("POST", /session/);
  expect(started!.body).toBeFalsy();
});

test("a reached limit is explained, and the next attempt can succeed", async () => {
  backend.disturb("POST", /session/, {
    kind: "answer",
    status: 503,
    detail: "All demo places are in use. Please try again later.",
  });
  renderApp();
  await startDemo();
  expect(await screen.findByRole("alert")).toHaveTextContent(
    "All demo places are in use",
  );

  await startDemo();

  expect(
    await screen.findByRole("link", { name: "Open Customer Portal" }),
  ).toBeInTheDocument();
});

test("the start button is locked while the request is running", async () => {
  renderApp();
  await screen.findByRole("button", { name: "Start demo" });
  const release = backend.hold("POST", /session/);
  await startDemo();

  const button = screen.getByRole("button", { name: "Starting…" });
  expect(button).toBeDisabled();
  await userEvent.click(button);
  release();

  await screen.findByRole("link", { name: "Open Customer Portal" });
  expect(backend.received("POST", /session/)).toHaveLength(1);
});

test("the session is still there after a reload", async () => {
  backend.startSession();
  renderApp();
  expect(
    await screen.findByRole("link", { name: "Open Restaurant Portal" }),
  ).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Start demo" })).not.toBeInTheDocument();
});

test.each(["/customer", "/customer/orders/000001aa-1", "/restaurant"])(
  "%s asks for a session instead of showing data",
  async (path) => {
    renderApp(path);
    expect(
      await screen.findByRole("heading", { name: "Start a demo session first" }),
    ).toBeInTheDocument();
    expect(backend.received("GET", /orders|restaurants/)).toHaveLength(0);
  },
);

test("a server without demo mode is explained", async () => {
  backend.isDemoEnabled = false;
  renderApp("/customer");
  expect(
    await screen.findByText("Demo mode is switched off on this server."),
  ).toBeInTheDocument();
  expect(screen.queryByRole("button", { name: "Start demo" })).not.toBeInTheDocument();
});

test("a problem with the server can be tried again", async () => {
  backend.disturb("GET", /session/, { kind: "answer", status: 500, detail: "Oops" });
  backend.startSession();
  renderApp("/customer");
  expect(await screen.findByRole("alert")).toHaveTextContent("Oops");

  await userEvent.click(screen.getByRole("button", { name: "Try again" }));

  expect(await screen.findByRole("button", { name: "Place order" })).toBeInTheDocument();
});

test("each portal uses only the token of its own actor", async () => {
  const session = backend.startSession();
  backend.addOrder();
  const router = renderApp("/customer");
  await screen.findByRole("link", { name: /#000001/ });

  await act(() => router.navigate("/restaurant"));
  await screen.findByRole("article", { name: "Order #000001" });
  await act(() => router.navigate("/customer"));
  await screen.findByRole("link", { name: /#000001/ });

  // The choice of the actor shows a number for each of them, and each asks in their own name.
  const owners = new Set(
    backend
      .received("GET", /^\/api\/orders$/)
      .map(({ token }) => token!.replace(/-token-\d+$/, "")),
  );
  expect(owners).toEqual(
    new Set([...session.customers, ...session.restaurants].map(({ id }) => id)),
  );
  // Requests with the cookie carry no token, and the other way round.
  expect(backend.received("GET", /demo/).every(({ token }) => token === null)).toBe(true);
  expect(session.customers[0]!.id).not.toBe(session.restaurants[0]!.id);
});

test("ending the demo removes its data from the page", async () => {
  backend.startSession();
  backend.addOrder();
  renderApp("/customer");
  await screen.findByRole("link", { name: /#000001/ });

  await userEvent.click(screen.getByRole("button", { name: "End demo" }));

  expect(
    await screen.findByRole("heading", { name: "The demo session has ended" }),
  ).toBeInTheDocument();
  expect(screen.queryByText(/#000001/)).not.toBeInTheDocument();
  expect(backend.session).toBeNull();
});

test("a new session never shows data of the old one, not even for a moment", async () => {
  backend.startSession();
  backend.addOrder();
  renderApp("/customer");
  await screen.findByRole("link", { name: /#000001/ });
  await userEvent.click(screen.getByRole("button", { name: "End demo" }));
  const release = backend.hold("GET", /^\/api\/orders$/);

  await startDemo();

  const history = await screen.findByRole("region", {
    name: "Orders of Demo Customer 1",
  });
  expect(await within(history).findByText(/^Loading/)).toBeInTheDocument();
  expect(screen.queryByText(/#000001/)).not.toBeInTheDocument();
  release();
  expect(await screen.findByText("No orders yet")).toBeInTheDocument();
});

test("a session that expires on the server ends the page as well", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.startSession({ expires_in_seconds: 60, tokens_expire_in_seconds: 60 });
  renderApp("/restaurant");
  await screen.findByText(/^Paid orders appear here\./);

  backend.session = null;
  await act(() => vi.advanceTimersByTimeAsync(61_000));

  expect(
    await screen.findByRole("heading", { name: "The demo session has ended" }),
  ).toBeInTheDocument();
});

test("a refused token leads to the question whether the session still exists", async () => {
  backend.startSession();
  const order = backend.addOrder();
  renderApp(`/customer/orders/${order.id}`);
  await screen.findByRole("heading", { name: "Order #000001" });

  // Ended in another tab. This page still has a token.
  backend.session = null;
  await userEvent.click(screen.getByRole("button", { name: "Refresh" }));

  expect(
    await screen.findByRole("heading", { name: "The demo session has ended" }),
  ).toBeInTheDocument();
});

test("tokens are renewed before they expire, without anybody noticing", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  backend.startSession({ tokens_expire_in_seconds: 100 });
  renderApp("/restaurant");
  await screen.findByText(/^Paid orders appear here\./);
  const firstToken = backend.received("GET", /^\/api\/orders$/)[0]!.token;

  await act(() => vi.advanceTimersByTimeAsync(85_000));

  const last = backend.received("GET", /^\/api\/orders$/).at(-1)!;
  expect(last.token).toBe(backend.session!.restaurants[0]!.token);
  expect(last.token).not.toBe(firstToken);
  expect(screen.queryByRole("alert")).not.toBeInTheDocument();
});

test("a session from another tab never takes over silently", async () => {
  vi.useFakeTimers({ shouldAdvanceTime: true });
  const old = backend.startSession({ tokens_expire_in_seconds: 100 });
  const order = backend.addOrder();
  renderApp(`/customer/orders/${order.id}`);
  await screen.findByRole("heading", { name: "Order #000001" });

  // Another tab has ended the session and started a new one. The cookie is shared.
  const replacement = backend.startSession();
  expect(replacement.customers[0]!.id).not.toBe(old.customers[0]!.id);
  await act(() => vi.advanceTimersByTimeAsync(85_000));

  expect(
    await screen.findByText(/Another demo session was started in this browser/),
  ).toBeInTheDocument();
  // The new customer asks for the order in their own name and is refused.
  await waitFor(() =>
    expect(screen.getByText("This order could not be loaded")).toBeInTheDocument(),
  );
});
