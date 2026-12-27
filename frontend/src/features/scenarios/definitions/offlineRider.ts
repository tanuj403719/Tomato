import { getOrderTrace } from "@/api/operations";
import {
  acceptAs,
  bringRiders,
  checkAssignment,
  deliver,
  findRider,
  nameRiders,
  OFFER_LIMIT_SECONDS,
  placesNearby,
  prepareReadyOrder,
  readFleet,
  waitForOffers,
} from "@/features/scenarios/blocks";
import { checkPreconditions } from "@/features/scenarios/preconditions";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";
import type { ScenarioRider } from "@/features/scenarios/ScenarioRun";
import { formatMilliseconds, formatTime } from "@/lib/format";
import type { Order } from "@/types/api";

/** A phone stops sending, and dispatch no longer counts on its rider. */
export const offlineRider: ScenarioDefinition = {
  id: "offline-rider",
  name: "Offline Rider Detection",
  concept: "Presence, or how silence becomes information",
  description:
    "The nearest rider’s phone stops sending. After 60 real seconds the backend considers them offline, and a new order goes to the others. Then the phone comes back.",
  expectedSeconds: 65,
  maximumSeconds: 240,
  preconditions: ["workers", "free-riders", "time"],
  afterCancelling:
    "The order may still be looking for a rider. The paused rider stays offline until you start them in the rider portal.",
  lesson: [
    "Nobody can report “my phone is broken” with a broken phone. So the backend turns the question around: every phone sends its position every 5 seconds, and whoever is silent for 60 seconds counts as offline.",
    "One minute is a compromise. Shorter, and a rider in a tunnel would lose orders. Longer, and customers would wait for somebody who is not there.",
    "The time of the last position is stored in Redis, which answers from memory. With thousands of riders, writing it to PostgreSQL every 5 seconds would be the most frequent work of the whole system.",
  ],
  hasMap: true,
  createSteps: () => {
    let order: Order;
    let silent: ScenarioRider;
    return [
      checkPreconditions(),
      {
        title: "Bring all three riders online near the restaurant",
        limitSeconds: 30,
        work: async (run) => {
          await bringRiders(run, placesNearby(run));
        },
      },
      {
        title: "The phone of the nearest rider stops sending",
        limitSeconds: 20,
        work: async (run) => {
          silent = run.riders[0];
          silent.simulator.pause();
          // A last message may still be on its way.
          await run.sleep(1500);
          const { is_online, last_seen_at } = findRider(await readFleet(run), silent);
          run.check(
            `${silent.name} is still online, because a short silence means nothing`,
            is_online === true && last_seen_at !== null,
            `Last location at ${last_seen_at ? formatTime(last_seen_at) : "?"}.`,
          );
          run.note("Last confirmed location", formatTime(last_seen_at!));
        },
      },
      {
        title: "Wait until the backend considers the rider offline",
        limitSeconds: 90,
        work: async (run) => {
          const { onlineSeconds } = run.area;
          const start = findRider(await readFleet(run), silent).last_seen_at!;
          let lastOnline = 0;
          const fleet = await run.until({
            label: `${silent.name} is silent. Counts as online for`,
            endsAt: Date.parse(start) + onlineSeconds * 1000,
            read: () => readFleet(run),
            isDone: (state) => {
              const isOnline = findRider(state, silent).is_online === true;
              // Both times come from the server, so the clock of this computer does not matter.
              if (isOnline)
                lastOnline = Date.parse(state.measured_at) - Date.parse(start);
              return !isOnline;
            },
            describe: () => `Still online ${formatMilliseconds(lastOnline)} after it.`,
            everyMs: 2000,
          });
          const { last_seen_at } = findRider(fleet, silent);
          const silence = Date.parse(fleet.measured_at) - Date.parse(last_seen_at!);
          run.note("Still online after", formatMilliseconds(lastOnline));
          run.note("Found offline after", formatMilliseconds(silence));
          run.check(
            `${silent.name} is offline after ${onlineSeconds} seconds of silence`,
            last_seen_at === start && silence >= onlineSeconds * 1000,
            `${formatMilliseconds(silence)} without a location, by the clock of the server.`,
          );
          run.check(
            "The two other riders are still online",
            run.riders
              .slice(1)
              .every((rider) => findRider(fleet, rider).is_online === true),
            `Online: ${nameRiders(
              run,
              fleet.riders.filter(({ is_online }) => is_online).map(({ id }) => id),
            )}.`,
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
          run.check(
            `${silent.name} is not asked, although they were the nearest`,
            !asked.includes(silent.id),
            `Asked: ${nameRiders(run, asked)}.`,
          );
        },
      },
      {
        title: "An online rider accepts",
        limitSeconds: 20,
        work: async (run) => {
          const { offers } = await getOrderTrace(run.sessionId, order.id, run.signal);
          const rider = run.checkFound(
            "An online rider has an open offer",
            run.riders.find(({ id }) => id === offers[0]?.rider_id),
            `${offers.length} offers in total.`,
          );
          await acceptAs(run, rider, order.id);
          await checkAssignment(run, order.id, rider);
          await deliver(run, rider, order.id);
        },
      },
      {
        title: "The phone of the silent rider comes back",
        limitSeconds: 30,
        work: async (run) => {
          const startedAt = performance.now();
          silent.simulator.start();
          const back = await run.until({
            label: `Waiting for the first location of ${silent.name}`,
            read: async () => findRider(await readFleet(run), silent),
            isDone: ({ is_online }) => is_online === true,
            describe: () => "Still offline.",
          });
          run.check(
            `${silent.name} is online again, with the first message`,
            back.is_online === true,
            `${formatMilliseconds(performance.now() - startedAt)} after the restart of the phone.`,
          );
        },
      },
    ];
  },
};
