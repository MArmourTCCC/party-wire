"""Stable metadata for telephone-facing Party Wire services."""

from __future__ import annotations

from dataclasses import dataclass


@dataclass(frozen=True)
class TelephoneService:
    key: str
    name: str
    aliases: tuple[str, ...]


TELEPHONE_SERVICES: tuple[TelephoneService, ...] = (
    TelephoneService("weather", "Weather and local time", ("weather", "forecast")),
    TelephoneService("jokes", "Dial-a-Joke", ("joke", "dial a joke")),
    TelephoneService("stories", "Dial-a-Story", ("story", "dial a story")),
    TelephoneService(
        "podcasts",
        "Kids Podcast Line",
        ("podcast", "podcasts", "kids podcast", "kids podcasts"),
    ),
)
