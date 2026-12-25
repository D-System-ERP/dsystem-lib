from starlette.requests import Request


def client_address(request: Request | None) -> str | None:
    """The address our own proxy saw the caller at.

    It is the last one in ``X-Forwarded-For``: a proxy adds to the end, so whatever stands before it was written by the
    caller, who would pass for somebody new on every request.
    """
    if request is None:
        return None
    forwarded = request.headers.get("x-forwarded-for", "").rsplit(",", 1)[-1].strip()
    if forwarded:
        return forwarded
    return request.client.host if request.client else None
