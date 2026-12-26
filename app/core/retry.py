"""Delays between repeated attempts."""

import random


# Decides how long to wait after a failure.
def calculate_retry_delay(
    failures: int, base_seconds: float, max_seconds: float
) -> float:
    """Return a delay that doubles with each failure, up to a limit.

    The result is shortened by a random part of up to a quarter (jitter).
    Otherwise everyone who failed at the same moment would also return at the
    same moment, and overload a server that has just recovered.

    Args:
        failures: Number of failures in a row, starting at 1.
        base_seconds: Longest delay after the first failure.
        max_seconds: Longest delay after any failure.

    Returns:
        The delay in seconds.
    """
    # The exponent is limited because a huge power does not fit into a float.
    delay = min(max_seconds, base_seconds * 2 ** min(failures - 1, 30))
    return delay * random.uniform(0.75, 1)
