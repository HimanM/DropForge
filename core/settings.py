from __future__ import annotations

import re
from typing import Any, TypedDict, TYPE_CHECKING

from yarl import URL

from core.utils import json_load, json_save
from core.constants import SETTINGS_PATH, DEFAULT_LANG, PriorityMode

if TYPE_CHECKING:
    from main import ParsedArgs


class SettingsFile(TypedDict):
    proxy: URL
    language: str
    dark_mode: bool
    exclude: set[str]
    priority: list[str]
    streamers: list[str]
    idle_streamer_watch: bool
    autostart_tray: bool
    connection_quality: int
    tray_notifications: bool
    enable_badges_emotes: bool
    auto_farm_badges: bool
    skip_unfinishable_drops: bool
    completed_badges: set[str]
    available_drops_check: bool
    trust_allowed_channels: bool
    farm_unlinked: bool
    priority_mode: PriorityMode
    predictions: PredictionSettings


class PredictionSettings(TypedDict):
    auto_bet: bool
    always_bet_underdog: bool
    dry_run: bool
    risk_level: int
    min_stake: int
    max_stake: int
    reserve: int
    min_users: int
    min_pool: int
    edge_percent: float
    short_window_seconds: int
    short_lead_seconds: int
    long_delay_seconds: int
    long_lead_seconds: int


def validate_prediction_settings(value: Any) -> PredictionSettings:
    if not isinstance(value, dict):
        raise ValueError("predictions must be an object.")
    expected = set(PredictionSettings.__required_keys__)
    if set(value) != expected:
        raise ValueError("predictions contains unsupported or missing settings.")
    for key in ("auto_bet", "always_bet_underdog", "dry_run"):
        if not isinstance(value[key], bool):
            raise ValueError(f"predictions.{key} must be true or false.")
    for key in expected - {"auto_bet", "always_bet_underdog", "dry_run", "edge_percent"}:
        if not isinstance(value[key], int) or isinstance(value[key], bool):
            raise ValueError(f"predictions.{key} must be an integer.")
    if value["min_stake"] != -1 and not 10 <= value["min_stake"] <= 250_000:
        raise ValueError("Minimum stake must be -1 (automatic) or 10–250,000.")
    if not 10 <= value["max_stake"] <= 250_000:
        raise ValueError("Maximum stake must be 10–250,000.")
    if value["min_stake"] != -1 and value["min_stake"] > value["max_stake"]:
        raise ValueError("Minimum stake cannot exceed maximum stake.")
    bounds = {
        "risk_level": (0, 2),
        "reserve": (0, 10_000_000), "min_users": (2, 1_000_000),
        "min_pool": (0, 1_000_000_000), "short_window_seconds": (60, 1_800),
        "short_lead_seconds": (1, 30), "long_delay_seconds": (10, 1_800),
        "long_lead_seconds": (0, 1_800),
    }
    for key, (minimum, maximum) in bounds.items():
        if not minimum <= value[key] <= maximum:
            raise ValueError(f"predictions.{key} must be between {minimum:,} and {maximum:,}.")
    edge = value["edge_percent"]
    if not isinstance(edge, (int, float)) or isinstance(edge, bool) or not 0 <= edge <= 100:
        raise ValueError("Minimum edge must be 0–100 percent.")
    return dict(value)  # type: ignore[return-value]


default_settings: SettingsFile = {
    "proxy": URL(),
    "priority": [],
    "streamers": [],
    "idle_streamer_watch": True,
    "exclude": set(),
    "dark_mode": False,
    "autostart_tray": False,
    "connection_quality": 1,
    "language": DEFAULT_LANG,
    "tray_notifications": True,
    "enable_badges_emotes": False,
    "auto_farm_badges": False,
    "skip_unfinishable_drops": False,
    "completed_badges": set(),
    "available_drops_check": False,
    "trust_allowed_channels": False,
    "farm_unlinked": False,
    "priority_mode": PriorityMode.PRIORITY_ONLY,
    "predictions": {
        "auto_bet": False,
        "always_bet_underdog": False,
        "dry_run": True,
        "risk_level": 0,
        "min_stake": -1,
        "max_stake": 1000,
        "reserve": 1000,
        "min_users": 25,
        "min_pool": 2000,
        "edge_percent": 5.0,
        "short_window_seconds": 300,
        "short_lead_seconds": 2,
        "long_delay_seconds": 90,
        "long_lead_seconds": 0,
    },
}


class Settings:
    # from args
    log: bool
    tray: bool
    dump: bool
    # args properties
    debug_ws: int
    debug_gql: int
    logging_level: int
    # from settings file
    proxy: URL
    language: str
    dark_mode: bool
    exclude: set[str]
    priority: list[str]
    streamers: list[str]
    idle_streamer_watch: bool
    autostart_tray: bool
    connection_quality: int
    tray_notifications: bool
    enable_badges_emotes: bool
    auto_farm_badges: bool
    skip_unfinishable_drops: bool
    completed_badges: set[str]
    available_drops_check: bool
    trust_allowed_channels: bool
    farm_unlinked: bool
    priority_mode: PriorityMode
    predictions: PredictionSettings

    PASSTHROUGH = ("_settings", "_args", "_altered")

    def __init__(self, args: ParsedArgs):
        self._settings: SettingsFile = json_load(SETTINGS_PATH, default_settings)
        self._args: ParsedArgs = args
        self._altered: bool = False

    # default logic of reading settings is to check args first, then the settings file
    def __getattr__(self, name: str, /) -> Any:
        if name in self.PASSTHROUGH:
            # passthrough
            return getattr(super(), name)
        elif hasattr(self._args, name):
            return getattr(self._args, name)
        elif name in self._settings:
            return self._settings[name]  # type: ignore[literal-required]
        return getattr(super(), name)

    def __setattr__(self, name: str, value: Any, /) -> None:
        if name in self.PASSTHROUGH:
            # passthrough
            return super().__setattr__(name, value)
        elif name in self._settings:
            self._settings[name] = value  # type: ignore[literal-required]
            self._altered = True
            return
        raise TypeError(f"{name} is missing a custom setter")

    def __delattr__(self, name: str, /) -> None:
        raise RuntimeError("settings can't be deleted")

    def alter(self) -> None:
        self._altered = True

    def save(self, *, force: bool = False) -> None:
        if self._altered or force:
            json_save(SETTINGS_PATH, self._settings, sort=True)


def normalize_streamer(value: str) -> str:
    value = value.strip()
    if value.lower().startswith(("twitch.tv/", "www.twitch.tv/", "m.twitch.tv/")):
        value = f"https://{value}"
    if "://" in value:
        url = URL(value)
        if url.host not in {"twitch.tv", "www.twitch.tv", "m.twitch.tv"}:
            raise ValueError("Streamer URL must be on twitch.tv.")
        value = url.path.strip("/").split("/", 1)[0]
    value = value.removeprefix("@").lower()
    if not re.fullmatch(r"[a-z0-9_]{1,25}", value):
        raise ValueError("Enter a valid Twitch streamer name or channel URL.")
    return value
