import { completeDelivery } from "@/features/scenarios/definitions/completeDelivery";
import { concurrentAcceptance } from "@/features/scenarios/definitions/concurrentAcceptance";
import { duplicateOrder } from "@/features/scenarios/definitions/duplicateOrder";
import { duplicateRefund } from "@/features/scenarios/definitions/duplicateRefund";
import { finishOpenOrders } from "@/features/scenarios/definitions/finishOpenOrders";
import { multipleActors } from "@/features/scenarios/definitions/multipleActors";
import { nearbyRiders } from "@/features/scenarios/definitions/nearbyRiders";
import { nearTimeout } from "@/features/scenarios/definitions/nearTimeout";
import { offerTimeout } from "@/features/scenarios/definitions/offerTimeout";
import { offlineRider } from "@/features/scenarios/definitions/offlineRider";
import { restaurantRejection } from "@/features/scenarios/definitions/restaurantRejection";
import { restaurantTimeout } from "@/features/scenarios/definitions/restaurantTimeout";
import { riderCapacity } from "@/features/scenarios/definitions/riderCapacity";
import type { ScenarioDefinition } from "@/features/scenarios/scenario";

/**
 * All demonstrations in the order of the page. The first one is the main one. The two that wait for
 * a real deadline of two minutes come last.
 */
export const scenarios: ScenarioDefinition[] = [
  completeDelivery,
  multipleActors,
  concurrentAcceptance,
  offerTimeout,
  offlineRider,
  riderCapacity,
  duplicateOrder,
  nearbyRiders,
  restaurantRejection,
  duplicateRefund,
  restaurantTimeout,
  nearTimeout,
];

/** Finds a scenario by its ID, also the helper that tidies up. */
export function findScenario(id: string): ScenarioDefinition | undefined {
  return [...scenarios, finishOpenOrders].find((scenario) => scenario.id === id);
}
