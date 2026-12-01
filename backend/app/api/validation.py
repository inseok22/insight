"""Validation responses for routes whose request body carries a password."""
from fastapi import HTTPException, Request
from fastapi.exceptions import RequestValidationError
from fastapi.routing import APIRoute


def fixed_validation_message_route(message: str) -> type[APIRoute]:
    """FastAPI's default 422 echoes the submitted body (also for malformed JSON); answer with a fixed message."""

    class FixedValidationMessageRoute(APIRoute):
        def get_route_handler(self):
            handler = super().get_route_handler()

            async def handle(request: Request):
                try:
                    return await handler(request)
                except RequestValidationError:
                    raise HTTPException(422, message) from None

            return handle

    return FixedValidationMessageRoute
