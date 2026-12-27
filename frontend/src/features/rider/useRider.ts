import { useMutation, useQuery, useQueryClient } from "@tanstack/react-query";
import { isOutcomeUnknown, type ApiError } from "@/api/errors";
import { acceptRiderOffer, getRiderStatus, listRiderOffers } from "@/api/riders";
import { actorKey, type Actor } from "@/features/session/actor";
import type { OfferAcceptance, RiderOffer, RiderStatus } from "@/types/api";

/** Pause between two questions about offers. An offer lasts only 30 seconds. */
export const OFFER_POLL_MS = 2_000;
/** Pause between two questions about capacity and presence. */
const STATUS_POLL_MS = 5_000;
/** How often an acceptance is repeated by itself after a lost answer. */
const ACCEPT_RETRIES = 2;

/** Names of the rider's data in the store. The rider's ID is part of each, see `actorKey`. */
const riderKeys = {
  offers: (rider: Actor) => actorKey(rider, "offers"),
  status: (rider: Actor) => actorKey(rider, "status"),
};

/**
 * Reads how many orders the rider carries and whether the backend considers them online.
 *
 * The number comes from the backend, which counts all active orders. Counting the orders on the
 * screen would be wrong as soon as there is a second page.
 */
export function useRiderStatus(rider: Actor) {
  return useQuery<RiderStatus, ApiError>({
    queryKey: riderKeys.status(rider),
    queryFn: ({ signal }) => getRiderStatus(rider.client, rider.id, signal),
    refetchInterval: STATUS_POLL_MS,
  });
}

/**
 * Reads the offers of a rider every two seconds.
 *
 * TanStack Query never starts a second request while the first one is running, and components that
 * need the same offers share one request.
 */
export function useRiderOffers(rider: Actor) {
  return useQuery<RiderOffer[], ApiError>({
    queryKey: riderKeys.offers(rider),
    queryFn: ({ signal }) => listRiderOffers(rider.client, rider.id, signal),
    refetchInterval: OFFER_POLL_MS,
    // An old offer is worthless, so it never counts as fresh.
    staleTime: 0,
  });
}

/** Returns a function that reads everything about a rider again. */
export function useRefreshRider(rider: Actor) {
  const queryClient = useQueryClient();
  return () => queryClient.invalidateQueries({ queryKey: actorKey(rider) });
}

/**
 * Accepts offers.
 *
 * The page never says "yours" before the backend has said so: at the same moment, another rider
 * may have been faster. Whatever the answer is, offers, deliveries and capacity are read again.
 *
 * After a lost answer, the same request is sent again. That is safe here: accepting the same offer
 * twice gives the same answer twice. For most other changes, it would not be.
 */
export function useAcceptOffer(rider: Actor) {
  const refresh = useRefreshRider(rider);
  return useMutation<OfferAcceptance, ApiError, RiderOffer>({
    mutationFn: (offer) => acceptRiderOffer(rider.client, rider.id, offer.offer_id),
    retry: (failures, error) => failures < ACCEPT_RETRIES && isOutcomeUnknown(error),
    // Returned, so the button stays locked until the new state is on the screen.
    onSettled: refresh,
  });
}
