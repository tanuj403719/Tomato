import type { Location } from "@/types/api";

/** What a marker stands for. Each kind has its own shape and colour. */
export type MapPointKind = "restaurant" | "rider" | "customer";

/** A place on the map. */
export interface MapPoint {
  /** Stays the same while the point moves, so its marker is moved and not created again. */
  id: string;
  kind: MapPointKind;
  /** For people, for example "Demo Rider 1". */
  label: string;
  /** State in a few words, for example "Online, 1 of 3 orders". */
  detail?: string;
  location: Location;
  /** True if nobody knows whether the point is still there. The marker is then pale. */
  isOld?: boolean;
  /** Small number at the marker, for example the orders that a rider carries. 0 draws nothing. */
  count?: number;
  /** Draws a dashed ring, for example around a rider who is being asked. */
  hasRing?: boolean;
}

/** A circle on the map, for example the area in which dispatch looks for riders. */
export interface MapArea {
  centre: Location;
  radiusKm: number;
}

/** Writes a position as text, with about one metre of precision. */
export function formatLocation({ lat, lng }: Location): string {
  return `${lat.toFixed(5)}, ${lng.toFixed(5)}`;
}
