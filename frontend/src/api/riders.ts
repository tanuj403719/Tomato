import type { AxiosInstance } from "axios";
import type {
  Location,
  OfferAcceptance,
  RiderLocationUpdate,
  RiderOffer,
  RiderStatus,
} from "@/types/api";

/*
 * Every function needs the client of the rider it is about. The backend compares the token with
 * the rider in the address, so a mix-up is refused and changes nothing.
 */

/** Reads a rider's capacity, and whether the backend considers them online. */
export async function getRiderStatus(
  client: AxiosInstance,
  riderId: string,
  signal?: AbortSignal,
): Promise<RiderStatus> {
  const { data } = await client.get<RiderStatus>(`/api/riders/${riderId}`, { signal });
  return data;
}

/**
 * Reports where a rider is. This also makes the rider online for the next 60 seconds.
 *
 * @returns What was stored, with the time of the server.
 */
export async function sendRiderLocation(
  client: AxiosInstance,
  riderId: string,
  location: Location,
  signal?: AbortSignal,
): Promise<RiderLocationUpdate> {
  const { data } = await client.post<RiderLocationUpdate>(
    `/api/riders/${riderId}/location`,
    location,
    { signal },
  );
  return data;
}

/** Lists the orders that the rider can accept right now. */
export async function listRiderOffers(
  client: AxiosInstance,
  riderId: string,
  signal?: AbortSignal,
): Promise<RiderOffer[]> {
  const { data } = await client.get<RiderOffer[]>(`/api/riders/${riderId}/offers`, {
    signal,
  });
  return data;
}

/**
 * Accepts an offer. The first valid acceptance of an order wins.
 *
 * Repeating a successful request returns the same answer and changes nothing, so it is safe after
 * a lost answer.
 */
export async function acceptRiderOffer(
  client: AxiosInstance,
  riderId: string,
  offerId: string,
): Promise<OfferAcceptance> {
  const { data } = await client.post<OfferAcceptance>(
    `/api/riders/${riderId}/offers/${offerId}/accept`,
  );
  return data;
}
