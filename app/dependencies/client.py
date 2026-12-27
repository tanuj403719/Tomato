"""The network address under which the attempts of a visitor are counted."""

from ipaddress import IPv6Address, IPv6Network, ip_address
from typing import Annotated

from fastapi import Depends, Request

# One customer of an internet provider gets at least this whole range of IPv6 addresses.
_IPV6_PREFIX_LENGTH = 64


# Finds out who is asking.
async def get_client_address(request: Request) -> str:
    """Return the address of the caller, in a form that is useful for counting.

    ``request.client`` is whoever opened the connection. If that is one of our own
    proxies (``TRUSTED_PROXIES``), a middleware has replaced it with the address that
    the proxy has reported. A header from anybody else was ignored, because everybody
    can write any address into it.

    With IPv6, a single household has billions of addresses. Counted one by one, it
    would have unlimited attempts. So all of them together count as one visitor.

    Args:
        request: The current request.

    Returns:
        An IPv4 address, an IPv6 network, or "unknown" if there is no address.
    """
    host = request.client.host if request.client else ""
    try:
        address = ip_address(host)
    except ValueError:
        return "unknown"
    if isinstance(address, IPv6Address):
        # An IPv4 address that is written like an IPv6 one: ::ffff:203.0.113.7
        if address.ipv4_mapped is not None:
            return str(address.ipv4_mapped)
        return str(IPv6Network((address, _IPV6_PREFIX_LENGTH), strict=False))
    return str(address)


# For routes that count attempts.
ClientAddress = Annotated[str, Depends(get_client_address)]
