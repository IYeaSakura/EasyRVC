"""Relay HTTP layer: one router per audience, mounted by :mod:`relay.server`."""

from fastapi import FastAPI

from . import agent_routes, client_routes, job_routes, song_routes

ROUTERS = (
    client_routes.router,
    job_routes.router,
    song_routes.router,
    agent_routes.router,
)


def register(app: FastAPI) -> None:
    for router in ROUTERS:
        app.include_router(router)


__all__ = ["ROUTERS", "register"]
