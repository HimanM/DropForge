import unittest
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from unittest.mock import Mock

from models.open_rewards import parse_open_rewards


class OpenRewardTests(unittest.TestCase):
    def setUp(self) -> None:
        self.now = datetime.now(timezone.utc)
        self.twitch = SimpleNamespace(
            badge_farming=True,
            settings=SimpleNamespace(
                completed_badges=set(),
                skip_unfinishable_drops=False,
            ),
            _auth_state=SimpleNamespace(user_id=42),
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


if __name__ == "__main__":
    unittest.main()
