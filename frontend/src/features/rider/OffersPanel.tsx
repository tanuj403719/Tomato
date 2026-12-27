import { BellRing } from "lucide-react";
import { isOutcomeUnknown, type ApiError } from "@/api/errors";
import { EmptyState } from "@/components/common/EmptyState";
import { ErrorState } from "@/components/common/ErrorState";
import { LoadingState } from "@/components/common/LoadingState";
import { Notice } from "@/components/common/Notice";
import { formatLocation } from "@/components/map/mapPoints";
import { Button } from "@/components/ui/button";
import { Card, CardHeader, CardTitle } from "@/components/ui/card";
import { useAcceptOffer, useRiderOffers } from "@/features/rider/useRider";
import type { RiderActor } from "@/features/session/actor";
import { useSecondsLeft } from "@/hooks/useSecondsLeft";
import { shortId } from "@/lib/format";
import type { RiderOffer } from "@/types/api";

/** Explains why an offer could not be accepted. The backend has the reason in its answer. */
function AcceptError({ error, orderId }: { error: ApiError; orderId: string }) {
  if (isOutcomeUnknown(error)) {
    return (
      <Notice tone="down">
        <p className="font-medium">
          We do not know whether you got order {shortId(orderId)}.
        </p>
        <p>
          {error.message} Look at your deliveries. If the offer is still here, you can
          safely accept it again.
        </p>
      </Notice>
    );
  }
  return (
    <Notice tone="down">
      <p className="font-medium">You did not get order {shortId(orderId)}.</p>
      <p>{error.message}</p>
    </Notice>
  );
}

/** One offer with its countdown. */
function OfferItem({
  offer,
  isAccepting,
  isLocked,
  onAccept,
}: {
  offer: RiderOffer;
  isAccepting: boolean;
  /** True while any offer is being accepted. */
  isLocked: boolean;
  onAccept: () => void;
}) {
  const secondsLeft = useSecondsLeft(offer.expires_at)!;
  const isExpired = secondsLeft <= 0;
  return (
    <li
      aria-label={`Offer for order ${shortId(offer.order_id)}`}
      className="space-y-3 p-5"
    >
      <div className="flex items-baseline justify-between gap-3">
        <h3 className="text-xl font-semibold">{shortId(offer.order_id)}</h3>
        {/* No live region: a screen reader would read every second aloud. */}
        <p className="font-medium tabular-nums">
          {isExpired ? "Expired" : `${secondsLeft} s left`}
        </p>
      </div>
      <p className="text-sm">
        Pickup at <span className="font-medium">{offer.restaurant.name}</span>,{" "}
        {offer.restaurant.address}
        <span className="block text-muted-foreground tabular-nums">
          {formatLocation(offer.restaurant.location)}
        </span>
      </p>
      <Button
        className="w-full sm:w-auto"
        disabled={isLocked || isExpired}
        onClick={onAccept}
      >
        {isAccepting ? "Accepting…" : "Accept"}{" "}
        <span className="sr-only">order {shortId(offer.order_id)}</span>
      </Button>
    </li>
  );
}

/** The orders that a rider can accept right now. */
export function OffersPanel({ rider }: { rider: RiderActor }) {
  const { data: offers, error, refetch } = useRiderOffers(rider);
  const accept = useAcceptOffer(rider);

  return (
    <Card aria-labelledby="offers-title">
      <CardHeader>
        <CardTitle id="offers-title">Offers</CardTitle>
      </CardHeader>
      <div className="empty:hidden [&>*]:m-5 [&>*]:mb-0">
        {accept.isSuccess && (
          <Notice tone="ok">
            Order {shortId(accept.data.order_id)} is yours. You find it under
            “Deliveries”.
          </Notice>
        )}
        {accept.isError && (
          <AcceptError error={accept.error} orderId={accept.variables.order_id} />
        )}
        {error && offers && (
          <Notice tone="warning">This may be out of date. {error.message}</Notice>
        )}
      </div>
      {offers ? (
        offers.length ? (
          <ul className="divide-y">
            {offers.map((offer) => (
              <OfferItem
                key={offer.offer_id}
                offer={offer}
                isLocked={accept.isPending}
                isAccepting={
                  accept.isPending && accept.variables.offer_id === offer.offer_id
                }
                onAccept={() => accept.mutate(offer)}
              />
            ))}
          </ul>
        ) : (
          <EmptyState icon={BellRing} title="No offers right now">
            Offers go to online riders near the restaurant when an order is ready. This
            list looks for new ones every two seconds.
          </EmptyState>
        )
      ) : error ? (
        <ErrorState
          title="The offers could not be loaded"
          message={error.message}
          onRetry={() => void refetch()}
        />
      ) : (
        <LoadingState label="Loading offers" />
      )}
    </Card>
  );
}
