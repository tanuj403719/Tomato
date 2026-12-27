"""The page /docs, on which everybody can read and try the API (Swagger UI).

FastAPI has such a page already. It loads the newest version 5 of Swagger UI from
another server. Whoever controls that server could then run any code on our page, which
is allowed to do everything that the visitor may do. So this page differs in two ways:

- It asks for one exact version and names its checksum (*Subresource Integrity*). If a
  single character of the file has changed, the browser refuses to run it.
- A *Content Security Policy* tells the browser from where the page may load anything.
"""

import base64
import hashlib

from fastapi import APIRouter
from fastapi.responses import HTMLResponse

router = APIRouter(include_in_schema=False)

# For another version, calculate new checksums:
#   curl -s ADDRESS_OF_THE_FILE | openssl dgst -sha384 -binary | openssl base64 -A
_SOURCE = "https://cdn.jsdelivr.net/npm/swagger-ui-dist@5.36.0"
_CODE_CHECKSUM = (
    "sha384-fUpRgC19yPykTqzdrUbdAg8NTiu16NEKf9U12J+IJWCg8/1mEI8f2+PEIz60Wyd+"
)
_STYLE_CHECKSUM = (
    "sha384-z/AtSaOHGn5MJ5auAHXUypohywlIWLBZo1jeGmhdpVIbCnFhxAH92cwdV41oyINc"
)

# Starts Swagger UI with the description of our API.
_START = (
    'SwaggerUIBundle({url: "/openapi.json", dom_id: "#swagger-ui", deepLinking: true});'
)
# With its checksum, exactly this script may run, and no other one within the page.
_START_CHECKSUM = base64.b64encode(hashlib.sha256(_START.encode()).digest()).decode()

_PAGE = f"""<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8">
    <meta name="viewport" content="width=device-width, initial-scale=1">
    <title>Tomato Live API</title>
    <link rel="stylesheet" href="{_SOURCE}/swagger-ui.css"
      integrity="{_STYLE_CHECKSUM}" crossorigin="anonymous">
  </head>
  <body>
    <div id="swagger-ui"></div>
    <script src="{_SOURCE}/swagger-ui-bundle.js"
      integrity="{_CODE_CHECKSUM}" crossorigin="anonymous"></script>
    <script>{_START}</script>
  </body>
</html>
"""

_CONTENT_SECURITY_POLICY = "; ".join(
    [
        # Everything that is not listed below is forbidden.
        "default-src 'none'",
        f"script-src {_SOURCE}/ 'sha256-{_START_CHECKSUM}'",
        # Swagger UI sets some styles directly at its elements.
        f"style-src {_SOURCE}/ 'unsafe-inline'",
        "img-src 'self' data:",
        # "Try it out" may only send requests to our own API.
        "connect-src 'self'",
        # No other website may show this page within its own.
        "frame-ancestors 'none'",
        "base-uri 'none'",
        "form-action 'none'",
    ]
)


# Handles GET /docs.
@router.get("/docs")
async def read_docs() -> HTMLResponse:
    """Return the page with Swagger UI."""
    return HTMLResponse(
        _PAGE, headers={"Content-Security-Policy": _CONTENT_SECURITY_POLICY}
    )
