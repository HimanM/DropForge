from __future__ import annotations

from datetime import datetime, timedelta, timezone
from typing import TYPE_CHECKING, Any
from urllib.parse import urlsplit

from core.constants import PriorityMode, State, URLType
from core.utils import Game, timestamp
from models.inventory import BaseDrop, DropsCampaign, TimedDrop

if TYPE_CHECKING:
    from models.channel import Channel
    from network.twitch import Twitch


OPEN_REWARDS_QUERY = {
    "operationName": "Quests",
    "query": "query Quests { rewardCampaignsAvailableToUser { id name startsAt endsAt "
    "externalURL aboutURL isSitewide game { id displayName slug boxArtURL } "
    "image { image1xURL } rewardGroups { id unlockRequirements { minuteWatchedGoal "
    "subsGoal turboSubsGoal eventTriggerGoal } categories { id displayName slug boxArtURL } "
    "rewards { id name redemptionURL thumbnailImage { image1xURL } } } } }",
    "variables": {},
}

OPEN_REWARD_PROGRESS_QUERY = {
    "operationName": "QuestProgress",
    "query": "query QuestProgress { currentUser { inventory { "
    "viewerRewardDropCampaignsInProgress { id rewardGroups { id name "
    "track lane "
    "progressCriteria { repeatableConfig { repeatableTimes resetIntervalSeconds } } "
    "self { status currentMinutesWatched currentSubs grantCount nextEligibleAt "
    "currentWindow { expiresAt } } rewards { id dropDetail { badge { setID version "
    "title imageURL } } } } } completedRewardCampaigns { id } } } }",
    "variables": {},
}

OPEN_REWARD_TRACKS_QUERY = (
    "query QuestTracks($id: ID!) { dropsCampaign(id: $id) { id rewardGroups { "
    "id track lane progressCriteria { repeatableConfig { repeatableTimes "
    "resetIntervalSeconds } } rewards { id dropDetail { badge { setID version "
    "title imageURL } } } } } }"
)

OPEN_REWARD_SELECTIONS_QUERY = (
    "query TrackSelections($tracks: [ID!]!) { trackSelections(tracks: $tracks) { "
    "track lane } }"
)


def _time(value: Any) -> datetime | None:
    if not isinstance(value, str) or not value:
        return None
    try:
        return timestamp(value)
    except (TypeError, ValueError):
        return None


def _game(data: Any) -> Game | None:
    if not isinstance(data, dict) or not data.get("id"):
        return None
    name = data.get("displayName") or data.get("name")
    if not name:
        return None
    return Game({"id": data["id"], "displayName": name, "slug": data.get("slug") or ""})


class OpenRewardDrop(TimedDrop):
    def __init__(
        self,
        campaign: OpenRewardCampaign,
        group: dict[str, Any],
        progress: dict[str, Any],
        user_id: str,
        reward_badges: dict[str, dict[str, Any]],
    ) -> None:
        requirements = group.get("unlockRequirements") or {}
        rewards = group.get("rewards") or []
        progress_rewards = {
            str(item.get("id")): ((item.get("dropDetail") or {}).get("badge") or {})
            for item in progress.get("rewards") or []
            if isinstance(item, dict)
        }
        benefits = []
        for reward in rewards:
            reward_id = str(reward.get("id") or "")
            badge = progress_rewards.get(reward_id) or reward_badges.get(reward_id, {})
            image = badge.get("imageURL") or (reward.get("thumbnailImage") or {}).get("image1xURL")
            benefits.append({
                "benefit": {
                    "id": reward_id,
                    "name": badge.get("title") or reward.get("name") or campaign.name,
                    "distributionType": "BADGE" if badge else "UNKNOWN",
                    "imageAssetURL": image or str(campaign.image_url),
                }
            })

        repeat = ((progress.get("progressCriteria") or {}).get("repeatableConfig") or {})
        self.repeat_times = max(1, int(repeat.get("repeatableTimes") or 1))
        me = progress.get("self") or {}
        self.status = str(me.get("status") or "NOT_STARTED").upper()
        self.verified = bool(progress)
        self.group_id = str(group["id"])
        self.grant_count = max(0, int(me.get("grantCount") or 0))
        self.next_eligible_at = _time(me.get("nextEligibleAt"))
        self.window_ends_at = _time((me.get("currentWindow") or {}).get("expiresAt"))
        progress_campaign_id = str(progress.get("campaign_id") or campaign.quest_id)
        claim_id = (
            f"{user_id}#{progress_campaign_id}#{group['id']}"
            if self.status == "CLAIMABLE" and user_id else None
        )
        claimed = self.status in {"CLAIMED", "FULFILLED"} and (
            self.repeat_times == 1 or self.grant_count >= self.repeat_times
        )
        current_minutes = max(0, int(me.get("currentMinutesWatched") or 0))
        if self.status == "CLAIMABLE":
            current_minutes = max(
                current_minutes, int(requirements.get("minuteWatchedGoal") or 0)
            )
        data = {
            "id": f"open:{campaign.quest_id}:{self.group_id}",
            "name": progress.get("name") or next(
                (str(item.get("name")) for item in rewards if item.get("name")), campaign.name
            ),
            "benefitEdges": benefits,
            "startAt": campaign.starts_at.isoformat(),
            "endAt": campaign.ends_at.isoformat(),
            "preconditionDrops": [],
            "requiredMinutesWatched": max(0, int(requirements.get("minuteWatchedGoal") or 0)),
            "self": {
                "dropInstanceID": claim_id,
                "isClaimed": claimed,
                "currentMinutesWatched": current_minutes,
            },
        }
        super().__init__(campaign, data, {})
        self.verification_until: datetime | None = None
        pending = self._twitch._open_reward_pending.get(self.id)
        if pending is not None:
            baseline, attempts, next_check = pending
            signature = self.progress_signature
            if signature != baseline:
                self._twitch._open_reward_pending.pop(self.id, None)
            else:
                now = datetime.now(timezone.utc)
                if next_check <= now:
                    attempts += 1
                    next_check = now + timedelta(
                        minutes=min(5 * 2 ** (attempts - 1), 60)
                    )
                    self._twitch._open_reward_pending[self.id] = (
                        baseline, attempts, next_check
                    )
                self.verification_until = next_check

    @property
    def progress_signature(self) -> tuple[bool, str, int, int]:
        return self.verified, self.status, self.real_current_minutes, self.grant_count

    @property
    def is_free_badge(self) -> bool:
        return super().is_free_badge

    def _base_earn_conditions(self) -> bool:
        return (
            BaseDrop._base_earn_conditions(self)
            and self.required_minutes > 0
            and not self.is_earned
            and (
                not getattr(self._twitch.settings, "skip_unfinishable_drops", False)
                or self.can_finish
            )
            and self._twitch.badge_farming
        )

    @property
    def current_minutes(self) -> int:
        now = datetime.now(timezone.utc)
        reset = (
            self.status in {"CLAIMED", "FULFILLED"}
            and self.grant_count < self.repeat_times
            and self.next_eligible_at is not None
            and self.next_eligible_at <= now
        ) or (self.window_ends_at is not None and self.window_ends_at <= now)
        current = (0 if reset else self.real_current_minutes) + self.extra_current_minutes
        return min(current, self.required_minutes) if self.required_minutes > 0 else current

    @property
    def is_earned(self) -> bool:
        return self.required_minutes > 0 and self.current_minutes >= self.required_minutes

    @property
    def periods_done(self) -> int:
        if self.repeat_times == 1 and self.status in {"CLAIMED", "FULFILLED"}:
            return 1
        return min(
            self.repeat_times,
            self.grant_count + int(self.status == "CLAIMABLE"),
        )

    @property
    def waiting_until(self) -> datetime | None:
        now = datetime.now(timezone.utc)
        if self.verification_until is not None and self.verification_until > now:
            return self.verification_until
        if self.next_eligible_at is not None and self.next_eligible_at > now:
            return self.next_eligible_at
        if (
            self.window_ends_at is not None
            and self.window_ends_at > now
            and self.current_minutes >= self.required_minutes
            and self.periods_done < self.repeat_times
        ):
            return self.window_ends_at
        return None

    def _bump_minutes(self, channel: Channel | None) -> bool:
        if not self.can_earn(channel):
            return False
        self.extra_current_minutes += 1
        self._on_state_changed()
        if not self.verified or self.current_minutes >= self.required_minutes:
            self.verification_until = datetime.now(timezone.utc) + timedelta(minutes=1)
            self._twitch._open_reward_pending[self.id] = (
                self.progress_signature, 0, self.verification_until
            )
            if self.verified:
                self._twitch.print(
                    f"Open Reward watch estimate reached for {self.name}; "
                    "waiting for Twitch confirmation."
                )
            else:
                self._twitch.print(
                    f"Checking Open Reward eligibility for {self.name}; "
                    "waiting for Twitch confirmation."
                )
            self._twitch.change_state(State.INVENTORY_FETCH)
        return False

    async def claim(self) -> bool:
        result = await self._claim()
        if result:
            self._twitch.print(f"Claimed Open Reward: {self.name}")
            self._twitch.change_state(State.INVENTORY_FETCH)
        return result


class OpenRewardCampaign(DropsCampaign):
    def __init__(
        self,
        twitch: Twitch,
        quest: dict[str, Any],
        group: dict[str, Any],
        progress: dict[str, Any],
        user_id: str,
        reward_badges: dict[str, dict[str, Any]],
    ) -> None:
        self._twitch = twitch
        self.quest_id = str(quest["id"])
        self.id = f"open:{self.quest_id}:{group['id']}"
        self.name = str(quest.get("name") or "Open Reward Campaign")
        categories = [game for item in group.get("categories") or [] if (game := _game(item))]
        quest_game = _game(quest.get("game"))
        if not categories and quest_game is not None:
            categories.append(quest_game)
        self.games = tuple(dict.fromkeys(categories))
        if not self.games:
            raise ValueError("Open Reward Campaign has no usable categories.")
        self.game = self.games[0]
        self.linked = True
        self.link_url = str(quest.get("aboutURL") or quest.get("externalURL") or "https://www.twitch.tv/drops/inventory")
        self.starts_at = timestamp(str(quest["startsAt"]))
        self.ends_at = timestamp(str(quest["endsAt"]))
        self._valid = True
        self.sitewide = bool(quest.get("isSitewide"))
        self.requires_drops_enabled = False
        self.requires_offer_check = not self.sitewide
        self.external_reward = any(
            (host := urlsplit(str(reward.get("redemptionURL") or "")).hostname)
            and host != "twitch.tv"
            and not host.endswith(".twitch.tv")
            for reward in group.get("rewards") or []
        )
        self.offer_ids = {self.quest_id, str(progress.get("campaign_id") or "")}
        self.offer_ids.discard("")
        self.allowed_channels = []
        image = (quest.get("image") or {}).get("image1xURL")
        if not image:
            raw_game = next(iter(group.get("categories") or []), quest.get("game") or {})
            image = raw_game.get("boxArtURL")
        self.image_url = URLType(str(image or "").replace("{width}x{height}", "285x380"))
        drop = OpenRewardDrop(self, group, progress, user_id, reward_badges)
        self.timed_drops = {drop.id: drop}

    @property
    def drop(self) -> OpenRewardDrop:
        return next(iter(self.timed_drops.values()))

    @property
    def eligible(self) -> bool:
        return self.drop.status != "UNKNOWN"

    @property
    def has_badge_or_emote(self) -> bool:
        return any(benefit.type.is_badge_or_emote() for benefit in self.drop.benefits)

    @property
    def has_free_badge(self) -> bool:
        return self.drop.is_free_badge

    @property
    def time_triggers(self) -> set[datetime]:
        return {
            value for value in (
                self.starts_at,
                self.ends_at,
                self.drop.next_eligible_at,
                self.drop.window_ends_at,
                self.drop.verification_until,
            ) if value is not None
        }

    @property
    def total_drops(self) -> int:
        return self.drop.repeat_times

    @property
    def claimed_drops(self) -> int:
        return self.drop.periods_done

    @property
    def completed_drops(self) -> int:
        return self.drop.periods_done

    @property
    def remaining_drops(self) -> int:
        return max(0, self.total_drops - self.completed_drops)

    @property
    def required_minutes(self) -> int:
        return self.drop.required_minutes * self.drop.repeat_times

    @property
    def remaining_minutes(self) -> int:
        completed = self.drop.grant_count * self.drop.required_minutes
        return max(0, self.required_minutes - completed - self.drop.current_minutes)

    @property
    def progress(self) -> float:
        return 1.0 if not self.required_minutes else 1 - self.remaining_minutes / self.required_minutes

    @property
    def finished(self) -> bool:
        return self.drop.periods_done >= self.drop.repeat_times

    def _base_can_earn(
        self, channel: Channel | None = None, ignore_channel_status: bool = False
    ) -> bool:
        if (
            not self._twitch.badge_farming
            or not self.priority_allowed
            or not self.eligible
            or not self.active
            or self.drop.waiting_until is not None
        ):
            return False
        if channel is None:
            return True
        if not ignore_channel_status and (not channel.online or channel.game not in self.games):
            return False
        return self.sitewide or bool(self.offer_ids & channel.available_campaign_ids)

    @property
    def priority_allowed(self) -> bool:
        return (
            not self.external_reward
            or self._twitch.settings.priority_mode is not PriorityMode.PRIORITY_ONLY
            or any(game.name in self._twitch.settings.priority for game in self.games)
        )

    def can_earn_within(self, stamp: datetime) -> bool:
        return (
            self._twitch.badge_farming
            and self.priority_allowed
            and self.eligible
            and self._valid
            and self.starts_at < stamp
            and self.ends_at > datetime.now(timezone.utc)
            and self.drop.waiting_until is None
            and self.drop._can_earn_within(stamp)
        )


def parse_open_rewards(
    twitch: Twitch,
    available_response: dict[str, Any],
    progress_response: dict[str, Any],
    group_lanes: dict[str, tuple[str, str]] | None = None,
    selected_lanes: dict[str, str] | None = None,
    completed_campaign_ids: set[str] | None = None,
    reward_badges: dict[str, dict[str, Any]] | None = None,
) -> list[OpenRewardCampaign]:
    available = (available_response.get("data") or {}).get("rewardCampaignsAvailableToUser")
    user = (progress_response.get("data") or {}).get("currentUser") or {}
    inventory = user.get("inventory") or {}
    if not isinstance(available, list) or not isinstance(inventory, dict):
        raise ValueError("Twitch did not return Open Reward Campaign data.")

    progress: dict[str, dict[str, Any]] = {}
    progress_campaigns = inventory.get("viewerRewardDropCampaignsInProgress") or []
    for campaign in progress_campaigns:
        for group in campaign.get("rewardGroups") or []:
            if group.get("id"):
                progress[str(group["id"])] = {**group, "campaign_id": campaign.get("id")}

    group_lanes = group_lanes or {}
    selected_lanes = selected_lanes or {}
    completed_campaign_ids = completed_campaign_ids or set()
    reward_badges = reward_badges or {}
    gated_reward_names = {
        str(reward["name"]).casefold()
        for quest in available
        for group in quest.get("rewardGroups") or []
        if any(
            int((group.get("unlockRequirements") or {}).get(key) or 0)
            for key in ("subsGoal", "turboSubsGoal", "eventTriggerGoal")
        )
        for reward in group.get("rewards") or []
        if reward.get("name")
    }
    lane_counts: dict[str, set[str]] = {}
    for track, lane in group_lanes.values():
        lane_counts.setdefault(track, set()).add(lane)

    user_id = str(getattr(twitch._auth_state, "user_id", ""))
    now = datetime.now(timezone.utc)
    campaigns: list[OpenRewardCampaign] = []
    for quest in available:
        quest_id = str(quest.get("id") or "")
        group_ids = {
            str(group.get("id"))
            for group in quest.get("rewardGroups") or []
            if group.get("id")
        }
        if quest_id in completed_campaign_ids and not group_ids.intersection(progress):
            continue
        starts = _time(quest.get("startsAt"))
        ends = _time(quest.get("endsAt"))
        if starts is None or ends is None or ends <= now:
            continue
        for group in quest.get("rewardGroups") or []:
            group_id = str(group.get("id") or "")
            lane = group_lanes.get(group_id)
            if (
                lane is not None
                and len(lane_counts.get(lane[0], ())) > 1
                and selected_lanes.get(lane[0]) != lane[1]
            ):
                continue
            needs = group.get("unlockRequirements") or {}
            required_subs = sum(
                int(needs.get(key) or 0)
                for key in ("subsGoal", "turboSubsGoal", "eventTriggerGoal")
            )
            reward_names = {
                str(reward["name"]).casefold()
                for reward in group.get("rewards") or []
                if reward.get("name")
            }
            categories = group.get("categories") or ([quest.get("game")] if quest.get("game") else [])
            if (
                int(needs.get("minuteWatchedGoal") or 0) <= 0
                or required_subs
                or not categories
                or (
                    group_id not in progress
                    and not reward_names.isdisjoint(gated_reward_names)
                )
            ):
                continue
            try:
                item = OpenRewardCampaign(
                    twitch,
                    quest,
                    group,
                    progress.get(group_id, {}),
                    user_id,
                    reward_badges,
                )
            except (KeyError, TypeError, ValueError):
                continue
            if item.drop.status != "UNKNOWN":
                campaigns.append(item)
    return campaigns


async def fetch_open_rewards(twitch: Twitch) -> list[OpenRewardCampaign]:
    available = await twitch.gql_request(OPEN_REWARDS_QUERY)
    progress = await twitch.gql_request(OPEN_REWARD_PROGRESS_QUERY)
    available_quests = (available.get("data") or {}).get("rewardCampaignsAvailableToUser") or []
    inventory = (((progress.get("data") or {}).get("currentUser") or {}).get("inventory") or {})
    progress_groups = {
        str(group.get("id")): group
        for campaign in inventory.get("viewerRewardDropCampaignsInProgress") or []
        for group in campaign.get("rewardGroups") or []
        if group.get("id")
    }
    tracked_quests = [
        quest for quest in available_quests
        if quest.get("id") and quest.get("rewardGroups")
    ]
    group_lanes: dict[str, tuple[str, str]] = {}
    selected_lanes: dict[str, str] = {}
    reward_badges: dict[str, dict[str, Any]] = {}
    if tracked_quests:
        operations = [
            {
                "operationName": "QuestTracks",
                "query": OPEN_REWARD_TRACKS_QUERY,
                "variables": {"id": str(quest["id"])},
            }
            for quest in tracked_quests
        ]
        answers = await twitch.gql_request(operations)
        for answer in answers:
            campaign = (answer.get("data") or {}).get("dropsCampaign") or {}
            for group in campaign.get("rewardGroups") or []:
                if group.get("id") and group.get("track") and group.get("lane"):
                    group_lanes[str(group["id"])] = (
                        str(group["track"]), str(group["lane"])
                    )
                for reward in group.get("rewards") or []:
                    badge = ((reward.get("dropDetail") or {}).get("badge") or {})
                    if reward.get("id") and badge:
                        reward_badges[str(reward["id"])] = badge
        choices = {
            track
            for track, _lane in group_lanes.values()
            if len({lane for candidate, lane in group_lanes.values() if candidate == track}) > 1
        }
        if choices:
            selections = await twitch.gql_request({
                "operationName": "TrackSelections",
                "query": OPEN_REWARD_SELECTIONS_QUERY,
                "variables": {"tracks": sorted(choices)},
            })
            for selection in (selections.get("data") or {}).get("trackSelections") or []:
                if selection.get("track") and selection.get("lane"):
                    selected_lanes[str(selection["track"])] = str(selection["lane"])
            for group in progress_groups.values():
                if group.get("track") and group.get("lane") and (group.get("self") or {}).get("status"):
                    selected_lanes.setdefault(str(group["track"]), str(group["lane"]))
    completed_campaign_ids = {
        str(campaign.get("id"))
        for campaign in inventory.get("completedRewardCampaigns") or []
        if campaign.get("id")
    }
    return parse_open_rewards(
        twitch,
        available,
        progress,
        group_lanes,
        selected_lanes,
        completed_campaign_ids,
        reward_badges,
    )
