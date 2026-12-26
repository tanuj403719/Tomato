"""Business rules for riders who look at their offers."""

import uuid
from collections.abc import Sequence

from app.core.security import Actor
from app.exceptions.riders import RiderAccessDeniedError
from app.models import RiderOffer
from app.repositories.rider_offers import RiderOfferRepository


# Shows riders what they can accept.
class RiderOfferService:
    """Reads offers. Reading changes nothing, not even an overdue offer."""

    # Stores the repository.
    def __init__(self, repository: RiderOfferRepository) -> None:
        """Create the service.

        Args:
            repository: Offer queries.
        """
        self._repository = repository

    # Lists the offers of one rider.
    async def list_active_offers(
        self, actor: Actor, rider_id: uuid.UUID
    ) -> Sequence[RiderOffer]:
        """Return the offers that the authenticated rider can still accept.

        Args:
            actor: The authenticated rider.
            rider_id: Rider from the URL.

        Returns:
            The offers, the one that ends first at the beginning.

        Raises:
            RiderAccessDeniedError: If the rider asks for someone else's offers.
        """
        if actor.id != rider_id:
            raise RiderAccessDeniedError("You can only see your own offers")
        return await self._repository.list_active(rider_id)
