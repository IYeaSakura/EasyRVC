"""Errors shared by the relay agent and its helpers."""

from __future__ import annotations


class TaskReassigned(RuntimeError):
    """The relay no longer wants this agent to work on the job."""
