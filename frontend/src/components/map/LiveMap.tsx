import {
  divIcon,
  latLng,
  latLngBounds,
  type DivIcon,
  type LatLngExpression,
} from "leaflet";
import "leaflet/dist/leaflet.css";
import { useEffect, useState } from "react";
import {
  Circle,
  MapContainer,
  Marker,
  Polyline,
  TileLayer,
  Tooltip,
  useMap,
  useMapEvents,
} from "react-leaflet";
import type { MapArea, MapPoint, MapPointKind } from "@/components/map/mapPoints";
import { config } from "@/config";
import type { Location } from "@/types/api";

/*
 * Leaflet draws maps in the browser. It puts square images ("tiles") of a map server side by side
 * and lets us place markers on them. React Leaflet offers it as components: when the position of
 * a <Marker> changes, only this marker moves, and the map stays as it is.
 *
 * This file is the only one that uses both libraries, and it is loaded only when a map is needed.
 */

/** Dark grey of the design. Leaflet draws outside of our stylesheet, so it needs the value. */
const DARK = "oklch(0.24 0.02 245)";
/** Tomato red of the design. */
const RED = "oklch(0.555 0.19 31)";

/** Shape of each kind: a square, a circle and a pointed pin. Not only the colour differs. */
const SHAPES: Record<MapPointKind, string> = {
  restaurant: `<path d="M3 3h26v26H3z" fill="${DARK}"/>`,
  rider: `<circle cx="16" cy="16" r="13" fill="${RED}"/>`,
  customer: '<path d="M16 31 4 17V3h24v14z" fill="oklch(0.5 0.18 258)"/>',
};

/** First letter of each kind, inside the shape. */
const LETTERS: Record<MapPointKind, string> = {
  restaurant: "R",
  rider: "B",
  customer: "C",
};

/** Everything that decides about the look of a marker. */
interface IconLook {
  kind: MapPointKind;
  isOld: boolean;
  isSelected: boolean;
  hasRing: boolean;
  count: number;
}

/** Builds the picture of a marker. It contains no text from outside, so it can be plain HTML. */
function createIcon({ kind, isOld, isSelected, hasRing, count }: IconLook): DivIcon {
  // The shape is 32 pixels wide. Around it, there is room for a ring only if there is one:
  // a larger marker would catch clicks that are meant for its neighbour.
  const margin = isSelected || hasRing ? 8 : 0;
  const size = 32 + 2 * margin;
  return divIcon({
    className: "",
    iconSize: [size, size],
    iconAnchor: [size / 2, kind === "customer" ? margin + 31 : size / 2],
    html: `<svg viewBox="${-margin} ${-margin} ${size} ${size}" width="${size}" height="${size}" aria-hidden="true">
      ${isSelected ? `<circle cx="16" cy="16" r="21.5" fill="white" fill-opacity="0.75" stroke="${DARK}" stroke-width="3"/>` : ""}
      ${hasRing ? `<circle cx="16" cy="16" r="${isSelected ? 17 : 19}" fill="none" stroke="${RED}" stroke-width="3" stroke-dasharray="6 4"/>` : ""}
      <g opacity="${isOld ? 0.55 : 1}">
        <g stroke="white" stroke-width="2"${isOld ? ' stroke-dasharray="4 3"' : ""}>${SHAPES[kind]}</g>
        <text x="16" y="21" text-anchor="middle" fill="white" font-size="14" font-weight="700">${LETTERS[kind]}</text>
      </g>
      ${count ? `<circle cx="25" cy="7" r="7" fill="${DARK}" stroke="white" stroke-width="1.5"/><text x="25" y="10.7" text-anchor="middle" fill="white" font-size="10.5" font-weight="700">${count}</text>` : ""}
    </svg>`,
  });
}

/** Icons that have been created, by look. */
const icons = new Map<string, DivIcon>();

/**
 * Returns the icon for a look. The same look always gives the same object: a new one would make
 * Leaflet build the marker again, and a click at this moment would be lost.
 */
function getIcon(look: IconLook): DivIcon {
  const key = JSON.stringify(look);
  const icon = icons.get(key) ?? createIcon(look);
  icons.set(key, icon);
  return icon;
}

/** Converts our format into the one of Leaflet. */
const toLatLng = ({ lat, lng }: Location): LatLngExpression => [lat, lng];

/**
 * Chooses the visible part of the map.
 *
 * All points are shown at first, and again when a point appears, disappears, or leaves the visible
 * part. In between, the map stays as the visitor has left it. Otherwise it would jump back every
 * five seconds. The same holds for the area.
 */
function Viewport({ points, areas }: { points: MapPoint[]; areas: MapArea[] }) {
  const map = useMap();
  const ids = [
    ...points.map(({ id }) => id),
    ...areas.map(({ radiusKm }) => `area ${radiusKm}`),
  ].join(" ");
  const [shownIds, setShownIds] = useState("");
  useEffect(() => {
    if (!points.length) return;
    const bounds = latLngBounds(
      points.map(({ location }) => toLatLng(location) as [number, number]),
    );
    if (ids === shownIds && map.getBounds().contains(bounds)) return;
    // The width of a circle in metres. It is only shown completely when it appears.
    for (const { centre, radiusKm } of areas) {
      bounds.extend(latLng(toLatLng(centre)).toBounds(radiusKm * 2000));
    }
    map.fitBounds(bounds, { padding: [48, 48], maxZoom: 16, animate: false });
    // eslint-disable-next-line react-hooks/set-state-in-effect -- the map lives outside of React
    setShownIds(ids);
  }, [map, points, areas, ids, shownIds]);
  return null;
}

/** Reports a click on the map. */
function ClickListener({ onPick }: { onPick: (location: Location) => void }) {
  useMapEvents({
    click: ({ latlng }) => {
      // On a map that shows the world several times, a click can be beyond 180 degrees.
      const { lat, lng } = latlng.wrap();
      onPick({ lat, lng });
    },
  });
  return null;
}

/** What a map shows. */
export interface LiveMapProps {
  points: MapPoint[];
  /** Ends of a dashed straight line. It is no route: nobody has calculated any roads. */
  line?: [Location, Location] | null;
  /** Circles below the markers. */
  areas?: MapArea[];
  /** Called with the place of a click. Without it, the map is only for looking. */
  onPick?: (location: Location) => void;
  /** Called with the ID of a clicked marker. */
  onSelect?: (id: string) => void;
  /** The chosen marker gets a ring. */
  selectedId?: string | null;
  /** Called when the images of the map cannot be loaded, and when they work again. */
  onTilesFailed: (hasFailed: boolean) => void;
}

/** Always the same empty list, so that a map without circles is not drawn again for nothing. */
const NO_AREAS: MapArea[] = [];

/** The map itself. Use `MapPanel`, which loads it and also shows everything in words. */
export default function LiveMap({
  points,
  line,
  areas = NO_AREAS,
  onPick,
  onSelect,
  selectedId,
  onTilesFailed,
}: LiveMapProps) {
  return (
    <MapContainer
      center={points[0] ? toLatLng(points[0].location) : [0, 0]}
      zoom={14}
      // Scrolling the page should not zoom the map by accident.
      scrollWheelZoom={false}
      className={`size-full ${onPick ? "[&.leaflet-grab]:cursor-crosshair" : ""}`}
    >
      <TileLayer
        url={config.mapTileUrl}
        attribution={config.mapAttribution}
        maxZoom={19}
        eventHandlers={{
          tileerror: () => onTilesFailed(true),
          tileload: () => onTilesFailed(false),
        }}
      />
      <Viewport points={points} areas={areas} />
      {onPick && <ClickListener onPick={onPick} />}
      {areas.map(({ centre, radiusKm }) => (
        <Circle
          key={`${centre.lat} ${centre.lng}`}
          center={toLatLng(centre)}
          radius={radiusKm * 1000}
          interactive={false}
          pathOptions={{
            color: "#5b6470",
            weight: 2,
            dashArray: "2 6",
            fillOpacity: 0.05,
          }}
        />
      ))}
      {line && (
        <Polyline
          positions={line.map((end) => toLatLng(end) as [number, number])}
          pathOptions={{
            color: "#5b6470",
            weight: 3,
            dashArray: "6 8",
            interactive: false,
          }}
        />
      )}
      {points.map(({ id, kind, label, detail, location, isOld, count, hasRing }) => (
        <Marker
          key={id}
          position={toLatLng(location)}
          icon={getIcon({
            kind,
            isOld: isOld ?? false,
            isSelected: id === selectedId,
            hasRing: hasRing ?? false,
            count: count ?? 0,
          })}
          eventHandlers={onSelect ? { click: () => onSelect(id) } : undefined}
          // A rider who waits at the restaurant must not disappear behind it.
          zIndexOffset={(kind === "rider" ? 1000 : 0) + (id === selectedId ? 2000 : 0)}
          // The same places are listed as text below the map. The keyboard need not stop here.
          keyboard={false}
        >
          <Tooltip>
            {label}
            {detail && `: ${detail}`}
          </Tooltip>
        </Marker>
      ))}
    </MapContainer>
  );
}
