import { render, screen } from "@testing-library/react";
import userEvent from "@testing-library/user-event";
import { Bike } from "lucide-react";
import { expect, test, vi } from "vitest";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorState } from "@/components/common/ErrorState";
import { LoadingState } from "@/components/common/LoadingState";
import { StatusIndicator, type StatusTone } from "@/components/common/StatusIndicator";
import { Button } from "@/components/ui/button";

test("every state has its own shape, so nobody depends on the colour", () => {
  const tones: StatusTone[] = ["ok", "warning", "down", "unknown", "planned"];
  const shapes = tones.map((tone) => {
    const { container } = render(<StatusIndicator tone={tone}>{tone}</StatusIndicator>);
    const shape = container.querySelector("svg");
    expect(shape).toHaveAttribute("aria-hidden", "true");
    return shape?.innerHTML;
  });
  expect(new Set(shapes).size).toBe(tones.length);
});

test("a button does not send forms by accident", async () => {
  const onSubmit = vi.fn((event: React.FormEvent) => event.preventDefault());
  render(
    <form onSubmit={onSubmit}>
      <Button>Plain</Button>
      <Button type="submit">Send</Button>
    </form>,
  );
  await userEvent.click(screen.getByRole("button", { name: "Plain" }));
  expect(onSubmit).not.toHaveBeenCalled();
  await userEvent.click(screen.getByRole("button", { name: "Send" }));
  expect(onSubmit).toHaveBeenCalledOnce();
});

test("a button can give its look to a link", () => {
  render(
    <Button asChild>
      <a href="/rider">Open</a>
    </Button>,
  );
  expect(screen.getByRole("link", { name: "Open" })).toHaveClass("bg-primary");
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

test("an error is announced and can be tried again", async () => {
  const onRetry = vi.fn();
  render(<ErrorState title="No orders" message="The API is busy." onRetry={onRetry} />);
  expect(screen.getByRole("alert")).toHaveTextContent("The API is busy.");
  await userEvent.click(screen.getByRole("button", { name: "Try again" }));
  expect(onRetry).toHaveBeenCalledOnce();
});

test("an error without a way to repeat has no button", () => {
  render(<ErrorState title="No orders" message="This is not allowed." />);
  expect(screen.queryByRole("button")).not.toBeInTheDocument();
});

test("loading is said in words, because grey bars are silent", () => {
  render(<LoadingState label="Loading orders" />);
  expect(screen.getByRole("status")).toHaveTextContent("Loading orders");
});

test("an empty area explains itself", () => {
  render(
    <EmptyState icon={Bike} title="No riders yet">
      Riders appear here after their first location.
    </EmptyState>,
  );
  expect(screen.getByText("No riders yet")).toBeInTheDocument();
  expect(screen.getByText(/after their first location/)).toBeInTheDocument();
});
