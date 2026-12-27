"""FastAPI dependency for answers that nobody may keep."""

from fastapi import Response


# Keeps tokens and session data out of every cache.
async def forbid_caching(response: Response) -> None:
    """Tell the browser and proxies not to store the response.

    Args:
        response: The response that is being prepared.
    """
    response.headers["Cache-Control"] = "no-store"
