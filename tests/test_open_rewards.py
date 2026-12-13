import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from core.constants import PriorityMode, State
from models.open_rewards import fetch_open_rewards, parse_open_rewards


class OpenRewardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime.now(timezone.utc)
        self.twitch = SimpleNamespace(
            badge_farming=True,
            settings=SimpleNamespace(
                completed_badges=set(),
                skip_unfinishable_drops=False,
                priority_mode=PriorityMode.PRIORITY_ONLY,
                priority=[],
            ),
            _auth_state=SimpleNamespace(user_id=42),
            _open_reward_pending={},
            gui=SimpleNamespace(inv=SimpleNamespace(update_drop=Mock())),
            print=Mock(),
            change_state=Mock(),
        )
        self.quest = {
            "id": "quest-1",
            "name": "Daily badge",
            "startsAt": (self.now - timedelta(days=1)).isoformat(),
            "endsAt": (self.now + timedelta(days=5)).isoformat(),
            "isSitewide": True,
            "aboutURL": "https://www.twitch.tv/drops/campaigns",
            "image": {"image1xURL": "https://example.test/quest.png"},
            "game": None,
            "rewardGroups": [{
                "id": "group-1",
                "unlockRequirements": {
                    "minuteWatchedGoal": 20,
                    "subsGoal": 0,
                    "turboSubsGoal": 0,
                    "eventTriggerGoal": 0,
                },
                "categories": [
                    {"id": "10", "displayName": "Game A", "slug": "game-a"},
                    {"id": "11", "displayName": "Game B", "slug": "game-b"},
                ],
                "rewards": [{
                    "id": "reward-1",
                    "name": "Badge",
                    "redemptionURL": "https://help.twitch.tv/s/article/chat-badges",
                    "thumbnailImage": {"image1xURL": "https://example.test/badge.png"},
                }],
            }],
        }

    def responses(self, *, sitewide=True, status="IN_PROGRESS", next_eligible=None):
        self.quest["isSitewide"] = sitewide
        available = {"data": {"rewardCampaignsAvailableToUser": [self.quest]}}
        progress = {"data": {"currentUser": {"inventory": {
            "viewerRewardDropCampaignsInProgress": [{
                "id": "progress-1",
                "rewardGroups": [{
                    "id": "group-1",
                    "name": "Badge",
                    "progressCriteria": {"repeatableConfig": {
                        "repeatableTimes": 3,
                        "resetIntervalSeconds": 86_400,
                    }},
                    "self": {
                        "status": status,
                        "currentMinutesWatched": 5,
                        "currentSubs": 0,
                        "grantCount": 1,
                        "nextEligibleAt": next_eligible,
                        "currentWindow": {"expiresAt": (self.now + timedelta(hours=3)).isoformat()},
                    },
                    "rewards": [{"id": "reward-1", "dropDetail": {"badge": {
                        "setID": "badge-1",
                        "version": "1",
                        "title": "Daily Badge",
                        "imageURL": "https://example.test/badge-large.png",
                    }}}],
                }],
            }],
            "completedRewardCampaigns": [],
        }}}}
        return available, progress

    def test_parses_repeat_progress_and_multiple_categories(self) -> None:
        campaigns = parse_open_rewards(self.twitch, *self.responses())

        self.assertEqual(len(campaigns), 1)
        campaign = campaigns[0]
        self.assertEqual([game.name for game in campaign.games], ["Game A", "Game B"])
        self.assertEqual(campaign.total_drops, 3)
        self.assertEqual(campaign.completed_drops, 1)
        self.assertEqual(campaign.required_minutes, 60)
        self.assertEqual(campaign.remaining_minutes, 35)
        self.assertAlmostEqual(campaign.progress, 25 / 60)

    def test_sitewide_campaign_accepts_category_without_classic_drops(self) -> None:
        campaign = parse_open_rewards(self.twitch, *self.responses())[0]
        channel = SimpleNamespace(
            online=True,
            game=campaign.games[1],
            available_campaign_ids=set(),
        )

        self.assertTrue(campaign.can_earn(channel))

    def test_open_rewards_never_displace_normal_drop_work(self) -> None:
        campaign = parse_open_rewards(self.twitch, *self.responses())[0]
        channel = SimpleNamespace(
            online=True,
            game=campaign.game,
            available_campaign_ids=set(),
        )

        self.twitch.badge_farming = False
        self.assertFalse(campaign.can_earn(channel))
        self.assertFalse(campaign.can_earn_within(self.now + timedelta(hours=1)))

    def test_non_sitewide_campaign_requires_channel_offer(self) -> None:
        campaign = parse_open_rewards(self.twitch, *self.responses(sitewide=False))[0]
        channel = SimpleNamespace(
            online=True,
            game=campaign.game,
            available_campaign_ids=set(),
        )

        self.assertFalse(campaign.can_earn(channel))
        channel.available_campaign_ids.add("quest-1")
        self.assertTrue(campaign.can_earn(channel))

    def test_daily_campaign_waits_for_next_window(self) -> None:
        available, progress = self.responses(
            status="CLAIMED",
            next_eligible=(self.now + timedelta(hours=8)).isoformat(),
        )
        campaign = parse_open_rewards(self.twitch, available, progress)[0]
        channel = SimpleNamespace(
            online=True,
            game=campaign.game,
            available_campaign_ids=set(),
        )

        self.assertFalse(campaign.can_earn(channel))

    def test_subscription_only_group_is_not_farmed_as_watch_time(self) -> None:
        group = self.quest["rewardGroups"][0]
        group["unlockRequirements"]["subsGoal"] = 1

        self.assertEqual(parse_open_rewards(self.twitch, *self.responses()), [])

    def test_non_badge_watch_reward_is_not_labeled_as_a_badge(self) -> None:
        available, progress = self.responses()
        reward = progress["data"]["currentUser"]["inventory"][
            "viewerRewardDropCampaignsInProgress"
        ][0]["rewardGroups"][0]["rewards"][0]
        reward["dropDetail"] = None

        campaign = parse_open_rewards(self.twitch, available, progress)[0]

        self.assertFalse(campaign.has_free_badge)
        self.assertTrue(campaign.can_earn())

    def test_external_reward_requires_priority_in_priority_only_mode(self) -> None:
        self.quest["rewardGroups"][0]["rewards"][0]["redemptionURL"] = (
            "https://bethesda.net/redeem"
        )
        campaign = parse_open_rewards(self.twitch, *self.responses())[0]

        self.assertFalse(campaign.can_earn())
        self.assertFalse(campaign.can_earn_within(self.now + timedelta(hours=1)))
        self.twitch.settings.priority_mode = PriorityMode.ENDING_SOONEST
        self.assertTrue(campaign.can_earn())
        self.twitch.settings.priority_mode = PriorityMode.PRIORITY_ONLY
        self.twitch.settings.priority.append("Game B")
        self.assertTrue(campaign.can_earn())
        self.assertTrue(campaign.can_earn_within(self.now + timedelta(hours=1)))

    def test_twitch_hosted_reward_remains_idle_badge_work(self) -> None:
        campaign = parse_open_rewards(self.twitch, *self.responses())[0]

        self.assertFalse(campaign.external_reward)
        self.assertTrue(campaign.can_earn())

    def test_completed_campaign_without_active_progress_is_not_farmed_again(self) -> None:
        available, progress = self.responses()
        progress["data"]["currentUser"]["inventory"][
            "viewerRewardDropCampaignsInProgress"
        ] = []
        self.assertEqual(
            parse_open_rewards(
                self.twitch,
                available,
                progress,
                completed_campaign_ids={"quest-1"},
            ),
            [],
        )

    def test_repeatable_completed_day_keeps_active_campaign(self) -> None:
        campaigns = parse_open_rewards(
            self.twitch,
            *self.responses(),
            completed_campaign_ids={"quest-1"},
        )

        self.assertEqual(len(campaigns), 1)

    def test_local_completion_waits_for_server_confirmation(self) -> None:
        campaign = parse_open_rewards(self.twitch, *self.responses())[0]
        drop = campaign.drop
        drop.real_current_minutes = 0
        drop.extra_current_minutes = drop.required_minutes - 1
        channel = SimpleNamespace(
            online=True,
            game=campaign.game,
            available_campaign_ids=set(),
        )

        drop._bump_minutes(channel)

        self.assertIn(drop.id, self.twitch._open_reward_pending)
        self.assertIsNotNone(drop.waiting_until)
        self.assertIn("waiting for Twitch confirmation", self.twitch.print.call_args.args[0])
        self.twitch.change_state.assert_called_with(State.INVENTORY_FETCH)

    def test_untracked_group_is_probed_for_one_minute_then_paused(self) -> None:
        available, progress = self.responses()
        progress["data"]["currentUser"]["inventory"][
            "viewerRewardDropCampaignsInProgress"
        ] = []
        campaign = parse_open_rewards(self.twitch, available, progress)[0]
        channel = SimpleNamespace(
            online=True,
            game=campaign.game,
            available_campaign_ids=set(),
        )

        campaign.drop._bump_minutes(channel)

        self.assertEqual(campaign.drop.extra_current_minutes, 1)
        self.assertIsNotNone(campaign.drop.waiting_until)
        self.assertIn("Checking Open Reward eligibility", self.twitch.print.call_args.args[0])
        self.twitch.change_state.assert_called_with(State.INVENTORY_FETCH)

    def test_untracked_watch_group_matching_paid_reward_is_locked(self) -> None:
        available, progress = self.responses()
        progress["data"]["currentUser"]["inventory"][
            "viewerRewardDropCampaignsInProgress"
        ] = []
        paid_group = {
            **self.quest["rewardGroups"][0],
            "id": "paid-group",
            "unlockRequirements": {
                "minuteWatchedGoal": 0,
                "subsGoal": 1,
                "turboSubsGoal": 0,
                "eventTriggerGoal": 0,
            },
        }
        self.quest["rewardGroups"].append(paid_group)

        self.assertEqual(parse_open_rewards(self.twitch, available, progress), [])

    def test_only_the_selected_reward_lane_is_farmed(self) -> None:
        second = {
            **self.quest["rewardGroups"][0],
            "id": "group-2",
            "rewards": [{
                "id": "reward-2",
                "name": "Other badge",
                "thumbnailImage": {"image1xURL": "https://example.test/other.png"},
            }],
        }
        self.quest["rewardGroups"].append(second)
        lanes = {
            "group-1": ("evolution", "red"),
            "group-2": ("evolution", "blue"),
        }

        campaigns = parse_open_rewards(
            self.twitch,
            *self.responses(),
            group_lanes=lanes,
            selected_lanes={"evolution": "blue"},
        )

        self.assertEqual([campaign.drop.group_id for campaign in campaigns], ["group-2"])


class OpenRewardFetchTests(unittest.IsolatedAsyncioTestCase):
    async def test_fetch_uses_selected_lane_for_unstarted_campaign(self) -> None:
        now = datetime.now(timezone.utc)
        group = {
            "id": "group-1",
            "unlockRequirements": {
                "minuteWatchedGoal": 20,
                "subsGoal": 0,
                "turboSubsGoal": 0,
                "eventTriggerGoal": 0,
            },
            "categories": [{"id": "10", "displayName": "Game", "slug": "game"}],
            "rewards": [{"id": "reward-1", "name": "First", "thumbnailImage": {}}],
        }
        second = {
            **group,
            "id": "group-2",
            "rewards": [{"id": "reward-2", "name": "Second", "thumbnailImage": {}}],
        }
        quest = {
            "id": "quest-1",
            "name": "Branching reward",
            "startsAt": (now - timedelta(hours=1)).isoformat(),
            "endsAt": (now + timedelta(hours=1)).isoformat(),
            "isSitewide": True,
            "image": {"image1xURL": "https://example.test/reward.png"},
            "game": None,
            "rewardGroups": [group, second],
        }
        available = {"data": {"rewardCampaignsAvailableToUser": [quest]}}
        progress = {"data": {"currentUser": {"inventory": {
            "viewerRewardDropCampaignsInProgress": [],
            "completedRewardCampaigns": [],
        }}}}
        tracks = [{"data": {"dropsCampaign": {"id": "quest-1", "rewardGroups": [
            {"id": "group-1", "track": "track", "lane": "first", "rewards": []},
            {"id": "group-2", "track": "track", "lane": "second", "rewards": [{
                "id": "reward-2",
                "dropDetail": {"badge": {
                    "setID": "set",
                    "version": "1",
                    "title": "Selected badge",
                    "imageURL": "https://example.test/badge.png",
                }},
            }]},
        ]}}}]
        selections = {"data": {"trackSelections": [
            {"track": "track", "lane": "second"},
        ]}}
        twitch = SimpleNamespace(
            gql_request=AsyncMock(side_effect=[available, progress, tracks, selections]),
            badge_farming=True,
            settings=SimpleNamespace(
                completed_badges=set(),
                skip_unfinishable_drops=False,
                priority_mode=PriorityMode.PRIORITY_ONLY,
                priority=[],
            ),
            _auth_state=SimpleNamespace(user_id=42),
            _open_reward_pending={},
            gui=SimpleNamespace(inv=SimpleNamespace(update_drop=Mock())),
            print=Mock(),
            change_state=Mock(),
        )

        campaigns = await fetch_open_rewards(twitch)

        self.assertEqual([campaign.drop.group_id for campaign in campaigns], ["group-2"])
        self.assertTrue(campaigns[0].has_free_badge)
        self.assertEqual(campaigns[0].drop.benefits[0].name, "Selected badge")


if __name__ == "__main__":
    unittest.main()
