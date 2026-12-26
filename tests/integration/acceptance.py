"""Helpers for tests of riders who accept offers."""

import uuid
from collections.abc import AsyncIterator, Sequence
from contextlib import asynccontextmanager
from datetime import timedelta
from typing import Any

from httpx import AsyncClient, Response
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncEngine, AsyncSession

from app.core.security import ActorRole
from app.db.base import Base
from app.models import DispatchJob, Order, RiderOffer
from app.models.enums import DispatchStatus, OfferStatus, OrderStatus
from tests.integration.dispatch import (
    add_ready_order,
    load_job,
    load_offers,
    load_order,
)
from tests.integration.order_api import TestActor, make_actor


# Offers a new order to riders, as the dispatch worker does.
async def offer_order(
    engine: AsyncEngine,
    rider_ids: Sequence[uuid.UUID],
    seconds_left: float = 30,
    **order_values: Any,
) -> tuple[uuid.UUID, list[uuid.UUID]]:
    """Save an order, its unfinished job and one pending offer per rider.

    Args:
        engine: Engine connected to the test database.
        rider_ids: Riders who are asked.
        seconds_left: Time until the offers end. Negative if they have ended.
        **order_values: Order values that replace the defaults.

    Returns:
        The order ID, and the offer IDs in the sequence of the riders.
    """
    values = {"dispatch_status": DispatchStatus.OFFER_PENDING} | order_values
    message = await add_ready_order(engine, **values)
    async with AsyncSession(engine, expire_on_commit=False) as session, session.begin():
        now = await session.scalar(select(func.clock_timestamp()))
        expires_at = now + timedelta(seconds=seconds_left)
        offers = [
            RiderOffer(
                id=uuid.uuid4(),
                order_id=message.order_id,
                rider_id=rider_id,
                status=OfferStatus.PENDING,
                offered_at=now - timedelta(minutes=1),
                expires_at=expires_at,
            )
            for rider_id in rider_ids
        ]
        session.add_all(offers)
        session.add(
            DispatchJob(
                order_id=message.order_id,
                event_id=message.event_id,
                offer_round=1,
                available_at=expires_at,
            )
        )
    return message.order_id, [offer.id for offer in offers]


# Sends an acceptance.
async def accept(
    client: AsyncClient,
    rider_id: uuid.UUID,
    offer_id: uuid.UUID | str,
    actor: TestActor | None = None,
) -> Response:
    """Accept an offer through the API.

    Args:
        client: Client for the application.
        rider_id: Rider in the URL.
        offer_id: Offer in the URL.
        actor: Actor whose token is sent; the rider in the URL when omitted.
    """
    actor = actor or make_actor(ActorRole.RIDER, str(rider_id))
    return await client.post(
        f"/api/riders/{rider_id}/offers/{offer_id}/accept", headers=actor.headers
    )


# Reads everything an acceptance can change.
async def load_state(engine: AsyncEngine, order_id: uuid.UUID) -> dict[str, Any]:
    """Return the committed state around an order in a comparable form.

    Args:
        engine: Engine connected to the test database.
        order_id: Order to look at.
    """
    order = await load_order(engine, order_id)
    job = await load_job(engine, order_id)
    offers = await load_offers(engine, order_id)
    return {
        "order": (
            order.rider_id,
            order.current_status,
            order.dispatch_status,
            order.updated_at,
        ),
        "job": job
        and (job.id, job.claim_token, job.finished_at, job.offer_round, job.updated_at),
        "offers": {
            offer.id: (offer.rider_id, offer.status, offer.responded_at)
            for offer in offers
        },
    }


# Counts what a rider carries.
async def count_active_orders(engine: AsyncEngine, rider_id: uuid.UUID) -> int:
    """Return the number of committed active orders of a rider.

    Args:
        engine: Engine connected to the test database.
        rider_id: Rider to look at.
    """
    async with AsyncSession(engine) as session:
        return await session.scalar(
            select(func.count())
            .select_from(Order)
            .where(
                Order.rider_id == rider_id,
                Order.current_status.in_([OrderStatus.READY, OrderStatus.PICKED_UP]),
            )
        )


# Holds up everyone who needs a certain row.
@asynccontextmanager
async def locked(
    engine: AsyncEngine, model: type[Base], row_id: uuid.UUID
) -> AsyncIterator[AsyncSession]:
    """Keep a row locked in a separate transaction while the block runs.

    Args:
        engine: Engine connected to the test database.
        model: Model of the row.
        row_id: Row to lock.

    Yields:
        The session that owns the lock. Its changes are committed at the end.
    """
    async with AsyncSession(engine) as session, session.begin():
        await session.get_one(model, row_id, with_for_update=True)
        yield session
