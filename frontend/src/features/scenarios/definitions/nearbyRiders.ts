import {
  acceptAs,
  bringRiders,
  checkAssignment,
  deliver,
  distanceToRestaurant,
  findRider,
  formatDistance,
  nameRiders,
  OFFER_LIMIT_SECONDS,
  placesAround,
  prepareReadyOrder,
  readFleet,
  waitForOffers,
} from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";
import type { Order } from "@/types/api";

/** Only riders within the search radius are asked. */
export const nearbyRiders: ScenarioDefinition = {
  id: "nearby-riders",
  name: "Nearby Rider Selection",
  concept: "Searching by place with a geospatial index",
  description:
    "Two riders wait inside the search radius and one outside. A new order is offered only to those inside, although the third one is online and has nothing to do.",
  expectedSeconds: 5,
  maximumSeconds: 120,
  preconditions: ["workers", "free-riders", "time"],
  afterCancelling: "The order may still be looking for a rider, or somebody may have it.",
  lesson: [
    "Redis keeps the positions of all riders in a geospatial index. It works like the squares of a city map: to find everybody near a place, you look into the few squares around it and not at the whole city.",
    "Distance alone does not decide. The dispatch worker also leaves out riders who are offline or full. Those who were never asked for this order come first, and among them the nearest.",
    "All distances here are straight lines, as a bird flies. The system knows no streets and no traffic, so this is not an arrival time.",
  ],
  hasMap: true,
  createSteps: () => {
    let order: Order;
    return [
      checkPreconditions(),
      {
        title: "Read the search radius from the server",
        limitSeconds: 15,
        work: async (run) => {
          const { search_radius_km } = await readFleet(run);
          run.note("Search radius", `${search_radius_km} km`);
          run.check(
            "The server says how far it searches",
            search_radius_km > 0,
            `${search_radius_km} km around the restaurant.`,
          );
        },
      },
      {
        title: "Put the riders at three different distances",
        limitSeconds: 30,
        work: async (run) => {
          const radius = run.area.radiusKm * 1000;
          const fleet = await bringRiders(
            run,
            placesAround(run, [0.2, 0.5, 1 + 1000 / radius]),
          );
          const meters = run.riders.map((rider) =>
            distanceToRestaurant(run, findRider(fleet, rider)),
          );
          run.riders.forEach(({ name }, index) =>
            run.note(
              name,
              `${formatDistance(meters[index]!)} in a straight line, ${
                meters[index]! <= radius ? "inside" : "outside"
              }`,
            ),
          );
          run.check(
            "Two riders are inside the radius, and one is outside",
            meters[0]! < meters[1]! && meters[1]! < radius && meters[2]! > radius,
            `Measured from the positions that the backend has stored: ${meters
              .map(formatDistance)
              .join(", ")}.`,
          );
          const outside = findRider(fleet, run.riders[2]);
          run.check(
            `Nothing but the distance speaks against ${outside.name}`,
            outside.is_online === true && outside.free_capacity > 0,
            `Online, with ${outside.free_capacity} free places.`,
          );
        },
      },
      {
        title: "Prepare an order until it is READY",
        limitSeconds: 30,
        work: async (run) => {
          order = await prepareReadyOrder(run);
        },
      },
      {
        title: "Verify who is asked",
        limitSeconds: OFFER_LIMIT_SECONDS,
        work: async (run) => {
          const asked = (await waitForOffers(run, order.id)).map(
            ({ rider_id }) => rider_id,
          );
          const [nearest, , outside] = run.riders;
          run.check(
            `${outside.name} is not asked, because they are too far away`,
            !asked.includes(outside.id),
            `Asked: ${nameRiders(run, asked)}.`,
          );
          run.check(
            `${nearest.name}, the nearest one, is among those who are asked`,
            asked.includes(nearest.id),
            asked.length === 1
              ? "The server asks one rider at a time, and began with the nearest."
              : `The server asks several riders at once, so both riders inside were asked together. Which of them is preferred cannot be seen in this run.`,
          );
        },
      },
      {
        title: "The nearest rider takes the order and delivers it",
        limitSeconds: 30,
        work: async (run) => {
          const [nearest] = run.riders;
          await acceptAs(run, nearest, order.id);
          await checkAssignment(run, order.id, nearest);
          await deliver(run, nearest, order.id);
        },
      },
    ];
  },
};
