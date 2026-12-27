import type { Location } from "@/types/api";

/** Length of one degree of latitude. */
const METERS_PER_DEGREE = 111_320;
/** The map of the backend ends at 85.05112878 degrees. This is a little less, because of rounding. */
const MAX_LATITUDE = 85.05;

/** Returns how many metres one degree of longitude is. It shrinks towards the poles. */
function metersPerDegreeLng(lat: number): number {
  return METERS_PER_DEGREE * Math.max(0.01, Math.cos((lat * Math.PI) / 180));
}

/**
 * Makes sure that a position is one the backend accepts.
 *
 * Six decimals are about 10 centimetres, which is more than enough. A longitude beyond 180
 * degrees continues on the other side of the world.
 */
export function toValidLocation({ lat, lng }: Location): Location {
  const wrapped = ((((lng + 180) % 360) + 360) % 360) - 180;
  return {
    lat: Number(Math.max(-MAX_LATITUDE, Math.min(MAX_LATITUDE, lat)).toFixed(6)),
    lng: Number(wrapped.toFixed(6)),
  };
}

/**
 * Measures the straight line between two points of a city, in metres.
 *
 * It treats the earth as flat, which is wrong by less than a metre at these distances.
 */
export function distanceMeters(from: Location, to: Location): number {
  const north = (to.lat - from.lat) * METERS_PER_DEGREE;
  const east = (to.lng - from.lng) * metersPerDegreeLng(from.lat);
  return Math.hypot(north, east);
}

/**
 * Moves a point some metres towards another one, in a straight line. It never goes too far.
 *
 * @returns The new point. Exactly the target if it is within reach.
 */
export function moveTowards(from: Location, to: Location, meters: number): Location {
  const distance = distanceMeters(from, to);
  if (distance <= meters) return to;
  const share = meters / distance;
  return toValidLocation({
    lat: from.lat + (to.lat - from.lat) * share,
    lng: from.lng + (to.lng - from.lng) * share,
  });
}

/**
 * Finds the point that is some metres away in a direction.
 *
 * @param from - Where to begin.
 * @param bearing - Direction in degrees: 0 is north, 90 is east.
 * @param meters - Straight distance.
 */
export function pointAt(from: Location, bearing: number, meters: number): Location {
  const angle = (bearing * Math.PI) / 180;
  return toValidLocation({
    lat: from.lat + (Math.cos(angle) * meters) / METERS_PER_DEGREE,
    lng: from.lng + (Math.sin(angle) * meters) / metersPerDegreeLng(from.lat),
  });
}

/** Direction and distance in metres of each rider's first position. */
const START_OFFSETS = [
  { bearing: 20, meters: 400 },
  { bearing: 140, meters: 700 },
  { bearing: 260, meters: 1000 },
];

/**
 * Chooses the first position of a rider near a place.
 *
 * Every rider gets another place, and all are close enough to receive offers.
 *
 * @param near - Middle of the area in which they work.
 * @param index - Number of the rider, starting with 0.
 */
export function startPosition(near: Location, index: number): Location {
  const { bearing, meters } = START_OFFSETS[index % START_OFFSETS.length]!;
  return pointAt(near, bearing, meters);
}
