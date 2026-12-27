import { cn } from "cn";
import { Component, lazy, Suspense, useState, type ReactNode } from "react";
import type { LiveMapProps } from "@/components/map/LiveMap";
import {
  formatLocation,
  type MapPoint,
  type MapPointKind,
} from "@/components/map/mapPoints";
import { Skeleton } from "@/components/ui/skeleton";

/**
 * `lazy` loads the file only when the component is drawn for the first time. The map libraries are
 * large, and most pages have no map.
 */
const LiveMap = lazy(() => import("@/components/map/LiveMap"));

const KIND_NAMES: Record<MapPointKind, string> = {
  restaurant: "Restaurant (square, R)",
  rider: "Rider (circle, B)",
  customer: "Delivery address (pin, C)",
};

/**
 * Catches errors while the map is loaded or drawn, so that the rest of the page keeps working.
 *
 * It is a class, because React offers this only to classes.
 */
class MapErrorBoundary extends Component<
  { fallback: ReactNode; children: ReactNode },
  { hasFailed: boolean }
> {
  override state = { hasFailed: false };

  /** React calls this when a component below has thrown an error. */
  static getDerivedStateFromError() {
    return { hasFailed: true };
  }

  override render() {
    return this.state.hasFailed ? this.props.fallback : this.props.children;
  }
}

/** One place in words. */
function PointText({ point }: { point: MapPoint }) {
  return (
    <>
      <span className="font-medium text-foreground">{point.label}</span>{" "}
      <span className="tabular-nums">{formatLocation(point.location)}</span>
      {" · "}
      {KIND_NAMES[point.kind]}
      {point.detail && ` · ${point.detail}`}
      {point.isOld && ", last known position"}
    </>
  );
}

interface MapPanelProps extends Omit<LiveMapProps, "onTilesFailed"> {
  /** What the map shows, for screen readers, for example "Map of your delivery". */
  label: string;
  /** Changes the size of the map. */
  mapClassName?: string;
  /**
   * False hides the list of places from the eye, for a small preview. Screen readers still read
   * it, because they cannot read the map.
   */
  hasVisibleList?: boolean;
}

/**
 * A map with markers, and the same information as text.
 *
 * The text is not only for people who cannot see the map. It also remains when the map server is
 * down: the positions come from our own backend. If markers can be chosen, the lines of the text
 * are buttons, so the keyboard can do everything that the mouse can.
 */
export function MapPanel({
  label,
  mapClassName,
  hasVisibleList = true,
  ...map
}: MapPanelProps) {
  const { points, line, onSelect, selectedId } = map;
  const [haveTilesFailed, setHaveTilesFailed] = useState(false);
  const unavailable = (
    <p className="flex size-full items-center justify-center px-5 text-center text-sm text-muted-foreground">
      The map could not be loaded. The positions are listed below.
    </p>
  );
  return (
    <div>
      {/* `isolate`: Leaflet uses high z-index values, which must not cover our menu. */}
      <div
        role="region"
        aria-label={label}
        className={cn(
          "isolate h-72 overflow-hidden rounded-md border bg-muted sm:h-80",
          mapClassName,
        )}
      >
        <MapErrorBoundary fallback={unavailable}>
          <Suspense
            fallback={
              <div role="status" className="size-full">
                <span className="sr-only">Loading the map</span>
                <Skeleton className="size-full" />
              </div>
            }
          >
            <LiveMap {...map} onTilesFailed={setHaveTilesFailed} />
          </Suspense>
        </MapErrorBoundary>
      </div>
      {haveTilesFailed && (
        <p role="status" className="mt-2 text-sm">
          The images of the map cannot be loaded at the moment. The markers and the list
          below are still correct.
        </p>
      )}
      <ul
        aria-label="Positions on the map"
        className={cn(
          "mt-2 text-sm text-muted-foreground",
          !hasVisibleList && !haveTilesFailed && "sr-only",
        )}
      >
        {points.map((point) => (
          <li key={point.id}>
            {onSelect ? (
              <button
                type="button"
                aria-pressed={point.id === selectedId}
                onClick={() => onSelect(point.id)}
                className="w-full rounded-sm px-2 py-1.5 text-left hover:bg-muted aria-pressed:bg-muted aria-pressed:shadow-[inset_3px_0_0_var(--foreground)]"
              >
                <PointText point={point} />
              </button>
            ) : (
              <PointText point={point} />
            )}
          </li>
        ))}
      </ul>
      {line && (
        <p className="text-sm text-muted-foreground">
          The dashed line is the straight connection, not a route along streets.
        </p>
      )}
    </div>
  );
}
