import { act, fireEvent, render, screen, waitFor } from "@testing-library/react";
import { beforeEach, expect, test, vi } from "vitest";
import { MapPanel } from "@/components/map/MapPanel";
import type { MapPoint } from "@/components/map/mapPoints";

/*
 * jsdom has no layout, so every element has the size 0 and no images are loaded. What the map looks
 * like is checked in a real browser.
 */

const RESTAURANT: MapPoint = {
  id: "restaurant",
  kind: "restaurant",
  label: "Demo Restaurant",
  location: { lat: 28.6, lng: 77.2 },
};
const RIDER: MapPoint = {
  id: "rider",
  kind: "rider",
  label: "Demo Rider",
  location: { lat: 28.61, lng: 77.21 },
};

beforeEach(() => {
  vi.spyOn(HTMLElement.prototype, "clientWidth", "get").mockReturnValue(600);
  vi.spyOn(HTMLElement.prototype, "clientHeight", "get").mockReturnValue(300);
});

test("a moving rider moves its marker, and the map stays the same", async () => {
  const { container, rerender } = render(
    <MapPanel label="Map" points={[RESTAURANT, RIDER]} />,
  );
  await waitFor(() =>
    expect(container.querySelectorAll(".leaflet-marker-icon")).toHaveLength(2),
  );
  const map = container.querySelector(".leaflet-container");
  const icons = [...container.querySelectorAll<HTMLElement>(".leaflet-marker-icon")];
  const before = icons.map((icon) => icon.style.transform);

  rerender(
    <MapPanel
      label="Map"
      points={[RESTAURANT, { ...RIDER, location: { lat: 28.605, lng: 77.205 } }]}
    />,
  );

  expect(container.querySelector(".leaflet-container")).toBe(map);
  expect([...container.querySelectorAll(".leaflet-marker-icon")]).toEqual(icons);
  expect(icons[0]!.style.transform).toBe(before[0]);
  expect(icons[1]!.style.transform).not.toBe(before[1]);
});

test("everything on the map is also there as text", async () => {
  render(
    <MapPanel
      label="Map"
      points={[RESTAURANT, { ...RIDER, isOld: true }]}
      line={[RIDER.location, RESTAURANT.location]}
    />,
  );
  const list = screen.getByRole("list", { name: "Positions on the map" });
  expect(list).toHaveTextContent("Demo Restaurant 28.60000, 77.20000");
  expect(list).toHaveTextContent("Demo Rider 28.61000, 77.21000");
  expect(list).toHaveTextContent("last known position");
  expect(screen.getByText(/not a route along streets/)).toBeInTheDocument();
  await screen.findByText("OpenStreetMap");
});

test("missing images are explained, and the text stays", async () => {
  const { container } = render(<MapPanel label="Map" points={[RESTAURANT]} />);
  const tile = await waitFor(() => {
    const image = container.querySelector(".leaflet-tile");
    expect(image).not.toBeNull();
    return image!;
  });
  act(() => void fireEvent.error(tile));
  expect(await screen.findByText(/images of the map cannot be loaded/)).toBeVisible();
  expect(screen.getByText("Demo Restaurant")).toBeInTheDocument();
});

test("a click reports the place, if the map allows it", async () => {
  const onPick = vi.fn();
  const { container } = render(
    <MapPanel label="Map" points={[RESTAURANT]} onPick={onPick} />,
  );
  const map = await waitFor(() => {
    const element = container.querySelector(".leaflet-container");
    expect(element).not.toBeNull();
    return element!;
  });
  fireEvent.click(map, { clientX: 300, clientY: 150 });
  expect(onPick).toHaveBeenCalledTimes(1);
  const [place] = onPick.mock.lastCall as [{ lat: number; lng: number }];
  // The middle of the map is the only point on it.
  expect(place.lat).toBeCloseTo(28.6, 2);
  expect(place.lng).toBeCloseTo(77.2, 2);
});
