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


default_settings: SettingsFile = {
    "proxy": URL(),
    "priority": [],
    "streamers": [],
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
