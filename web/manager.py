from __future__ import annotations

from dataclasses import asdict
from typing import Any, TYPE_CHECKING

from yarl import URL

from core.constants import LANG_PATH
from core.translate import _
from tui.manager import TUIChannels, TUIInventory, TUILogin, TUIManager

if TYPE_CHECKING:
    from models.inventory import DropsCampaign, TimedDrop
    from models.channel import Channel
    from network.twitch import Twitch
    from web.discord import DiscordNotifier


class WebLogin(TUILogin):
    def update(self, status: str, user_id: int | None) -> None:
        super().update(status, user_id)
        notifier = self._manager.notifier
        if user_id is not None and notifier is not None and notifier.auth_alert().get("kind") not in {"permissions", "verification", "login_error"}:
            notifier.auth_recovered()

    async def ask_auth_token(self) -> str:
        if self._manager.notifier is not None:
            self._manager.notifier.auth_issue("login_required", "The browser session needs authorization. Open DropForge to import a token or select Device login.")
        return await super().ask_auth_token()


class WebInventory(TUIInventory):
    def __init__(self, manager: WebManager) -> None:
        super().__init__(manager)
        self.campaigns: dict[str, DropsCampaign] = {}

    def clear(self) -> None:
        self.campaigns.clear()
        super().clear()

    async def add_campaign(self, campaign: DropsCampaign) -> None:
        self.campaigns[campaign.id] = campaign
        await super().add_campaign(campaign)
        if self._manager.notifier is not None:
            self._manager.notifier.observe_campaign(
                campaign, list(self._manager._twitch.settings.priority)
            )

    def update_drop(self, drop: TimedDrop) -> None:
        super().update_drop(drop)
        if self._manager.notifier is not None:
            self._manager.notifier.drop_updated(
                drop, list(self._manager._twitch.settings.priority),
                auto_farm_badges=bool(self._manager._twitch.settings.auto_farm_badges),
            )


class WebChannels(TUIChannels):
    def set_watching(self, channel: Channel) -> None:
        super().set_watching(channel)
        if self._manager.notifier is not None:
            self._manager.notifier.watching(self._manager, channel)


class WebManager(TUIManager):
    def __init__(self, twitch: Twitch, notifier: DiscordNotifier | None = None) -> None:
        super().__init__(twitch)
        self.notifier = notifier
        self.login = WebLogin(self)
        self.inv = WebInventory(self)
        self.channels = WebChannels(self)
        self._selected_channel_id: str | None = None

    def start(self) -> None:
        self._app_ready.set()

    async def wait_until_ready(self) -> None:
        return None

    def stop(self) -> None:
        self.progress.stop_timer()

    def set_games(self, games: set[Any]) -> None:
        super().set_games(games)
        if self.notifier is not None:
            self.notifier.finish_inventory()

    def badge_farming_started(self, games: list[Any]) -> None:
        if self.notifier is not None:
            self.notifier.badge_farming_started(self, games)

    def print(self, message: str) -> None:
        super().print(message)
        print(message, flush=True)
        if self.notifier is not None and message == _("status", "no_channel"):
            self.notifier.idle(self)
        elif self.notifier is not None and message.startswith(
            "Twitch still rejects persisted query "
        ):
            self.notifier.operational(
                "Twitch query unavailable", message, event_key=message.split(" after ", 1)[0]
            )

    def selected_channel_id(self) -> str | None:
        return self._selected_channel_id

    def select_channel(self, channel_id: str) -> bool:
        if channel_id not in self.channels._channel_map:
            return False
        self._selected_channel_id = channel_id
        self._switch_channel()
        return True

    def reload(self) -> None:
        self._reload()

    def invalidate_auth(self) -> None:
        self._invalidate_auth()

    def update_settings(self, payload: dict[str, Any]) -> None:
        if "priority" in payload or "exclude" in payload:
            priority = payload.get("priority", self.state.priority)
            exclude = payload.get("exclude", self.state.exclude)
            self._save_settings(",".join(priority), ",".join(exclude))
        if "streamers" in payload:
            self._twitch.settings.streamers = payload["streamers"]
            self._save_settings_update("Streamer priorities saved.")
            self._twitch.predictions.register_channels(list(self._twitch.channels.values()))
        if "idle_streamer_watch" in payload:
            self._set_idle_streamer_watch(payload["idle_streamer_watch"])
        if "predictions" in payload:
            self._set_prediction_settings(payload["predictions"])
        if "priority_mode" in payload:
            self._set_priority_mode(payload["priority_mode"])
        if "farm_unlinked" in payload:
            self._set_farm_unlinked(payload["farm_unlinked"])
        if "enable_badges_emotes" in payload:
            self._set_badges_emotes(payload["enable_badges_emotes"])
        if "auto_farm_badges" in payload:
            self._set_auto_farm_badges(payload["auto_farm_badges"])
        if "skip_unfinishable_drops" in payload:
            self._set_skip_unfinishable_drops(payload["skip_unfinishable_drops"])
        settings = self._twitch.settings
        restart_keys = {"proxy", "language", "connection_quality"}
        channel_keys = {"available_drops_check", "trust_allowed_channels"}
        for key in restart_keys | channel_keys:
            if key in payload:
                setattr(settings, key, URL(payload[key]) if key == "proxy" else payload[key])
        if (restart_keys | channel_keys) & payload.keys():
            settings.save()
            self._update_settings_text()
            self.print("Server settings saved. Restart the miner to apply connection changes.")

    @staticmethod
    def _drop(drop: TimedDrop) -> dict[str, Any]:
        receipts = getattr(drop.campaign._twitch, "pending_claims", None)
        pending = receipts is not None and receipts.pending(drop)
        open_reward = hasattr(drop, "group_id")
        return {
            "id": drop.id,
            "name": drop.name,
            "progress": drop.progress,
            "current_minutes": drop.current_minutes,
            "required_minutes": drop.required_minutes,
            "claimed": drop.is_claimed and not pending,
            "claim_pending": pending,
            "earned": drop.is_claimed if open_reward else drop.is_earned,
            "period_complete": drop.is_earned if open_reward else None,
            "periods_done": getattr(drop, "periods_done", None),
            "repeat_times": getattr(drop, "repeat_times", None),
            "next_period_at": (
                drop.waiting_until.isoformat()
                if open_reward and drop.waiting_until is not None else None
            ),
            "is_free_badge": drop.is_free_badge,
            "claimable": drop.can_claim,
            "starts": drop.starts_at.isoformat(),
            "ends": drop.ends_at.isoformat(),
            "benefits": [
                {"id": benefit.id, "name": benefit.name, "image_url": str(benefit.image_url)}
                for benefit in drop.benefits
            ],
        }

    def snapshot(self) -> dict[str, Any]:
        campaigns = []
        for campaign in self.inv.campaigns.values():
            summary = self.state.campaigns.get(campaign.id)
            campaigns.append(
                {
                    **(asdict(summary) if summary is not None else {}),
                    "linked": campaign.linked,
                    "eligible": campaign.eligible,
                    "categories": [
                        game.name
                        for game in getattr(campaign, "games", (campaign.game,))
                    ],
                    "category_image_url": str(campaign.image_url),
                    "link_url": campaign.link_url,
                    "drops": [self._drop(drop) for drop in campaign.drops],
                }
            )

        current = asdict(self.state.current_drop)
        if self.progress._drop is not None:
            current["category_image_url"] = str(self.progress._drop.campaign.image_url)
            current["benefits"] = [
                {"name": benefit.name, "image_url": str(benefit.image_url)}
                for benefit in self.progress._drop.benefits
            ]

        return {
            "status": self.state.status,
            "icon_state": self.state.icon_state,
            "login": asdict(self.state.login),
            "current_drop": current,
            "channels": [asdict(channel) for channel in self.state.channels.values()],
            "campaigns": campaigns,
            "websockets": [asdict(socket) for socket in self.state.websockets.values()],
            "settings": {
                "priority": self.state.priority,
                "streamers": self.state.streamers,
                "idle_streamer_watch": self.state.idle_streamer_watch,
                "predictions": self.state.prediction_settings,
                "exclude": self.state.exclude,
                "available_games": self.state.available_games,
                "priority_mode": self.state.priority_mode,
                "priority_modes": list(self.PRIORITY_MODE_LABELS.values()),
                "farm_unlinked": self.state.farm_unlinked,
                "enable_badges_emotes": self.state.enable_badges_emotes,
                "auto_farm_badges": self.state.auto_farm_badges,
                "skip_unfinishable_drops": self.state.skip_unfinishable_drops,
                "available_drops_check": bool(self._twitch.settings.available_drops_check),
                "trust_allowed_channels": bool(
                    getattr(self._twitch.settings, "trust_allowed_channels", False)
                ),
                "proxy": str(self._twitch.settings.proxy),
                "language": self._twitch.settings.language,
                "languages": ["English", *(path.stem for path in sorted(LANG_PATH.glob("*.json")))],
                "connection_quality": int(self._twitch.settings.connection_quality),
            },
            "selected_channel_id": self._selected_channel_id,
            "campaign_source": getattr(self._twitch, "campaign_source", "pending"),
            "predictions": self.state.predictions,
            "logs": self.state.logs[-200:],
        }
