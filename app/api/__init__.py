"""HTTP layer: one router per concern, mounted by :mod:`app.main`."""

from fastapi import FastAPI

from . import (
    auth_routes,
    convert_routes,
    job_routes,
    model_routes,
    relay_routes,
    song_routes,
    system_routes,
)

ROUTERS = (
    auth_routes.router,
    system_routes.router,
    model_routes.router,
    relay_routes.router,
    convert_routes.router,
    song_routes.router,
    job_routes.router,
)


def register(app: FastAPI) -> None:
    for router in ROUTERS:
        app.include_router(router)


__all__ = ["ROUTERS", "register"]
