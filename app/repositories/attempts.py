"""Limits on how often a network address may try something, counted in Redis."""

from redis.asyncio import Redis

from app.core.security import hash_text

# KEYS: counter. ARGV: window in seconds. Returns the number of attempts including this
# one, and the seconds until the counter starts again.
#
# Counting and setting the expiry must not be separated: a crash in between would leave
# a counter that never ends, and lock the address out forever.
_COUNT_SCRIPT = """
local count = redis.call('INCR', KEYS[1])
if count == 1 then
    redis.call('EXPIRE', KEYS[1], ARGV[1])
end
return {count, redis.call('TTL', KEYS[1])}
"""
# KEYS: counter. It can have ended in the meantime. DECR would then create a new one
# that starts below zero and never ends.
_FORGIVE_SCRIPT = """
if redis.call('EXISTS', KEYS[1]) == 1 then
    redis.call('DECR', KEYS[1])
end
"""


# Counts attempts for each network address.
class AttemptRepository:
    """Redis operations on counters that end by themselves.

    The key is ``<name>:<hash>``. Only the hash of an address is stored.
    """

    # Stores the client and prepares the scripts.
    def __init__(self, redis: Redis, name: str) -> None:
        """Create the repository.

        Args:
            redis: Shared Redis client.
            name: Start of the keys. Each kind of attempt needs a name of its own, so
                that one does not count for the other.
        """
        self._name = name
        self._count = redis.register_script(_COUNT_SCRIPT)
        self._forgive = redis.register_script(_FORGIVE_SCRIPT)

    # Counts one attempt.
    async def count(self, client: str, window_seconds: int) -> tuple[int, int]:
        """Add one to the attempts of a network address.

        Args:
            client: Address of the caller.
            window_seconds: Time after the first attempt at which counting restarts.

        Returns:
            The number of attempts, and the seconds until counting restarts.
        """
        count, wait = await self._count(
            keys=[self._make_key(client)], args=[window_seconds]
        )
        return count, wait

    # Takes one attempt back.
    async def forgive(self, client: str) -> None:
        """Take back the last attempt, because the code was right.

        All people in one building may share one address. Whoever knows the code does
        not guess, so nobody after them should have to wait.

        Args:
            client: Address of the caller.
        """
        await self._forgive(keys=[self._make_key(client)])

    # Names the counter of an address.
    def _make_key(self, client: str) -> str:
        """Return the key without revealing the address.

        Args:
            client: Address of the caller.
        """
        return f"{self._name}:{hash_text(client)}"
