import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from core.constants import State
from core.settings import normalize_streamer
from network.twitch import Twitch
from models.channel import Channel
from tui.manager import TUIChannels


class StreamerPriorityTests(unittest.IsolatedAsyncioTestCase):
    def client(self) -> Twitch:
        client = Twitch.__new__(Twitch)
        client.settings = SimpleNamespace(streamers=["example_streamer", "second"])
        client.wanted_games = ["priority-game", "other-game"]
        client.badge_farming = False
        client.watching_channel = SimpleNamespace(get_with_default=lambda default: default)
        return client

    def test_normalizes_login_and_twitch_url(self) -> None:
        self.assertEqual(normalize_streamer("@Example_Streamer"), "example_streamer")
        self.assertEqual(
            normalize_streamer("https://www.twitch.tv/Example_Streamer"), "example_streamer"
        )
        self.assertEqual(normalize_streamer("twitch.tv/Example_Streamer"), "example_streamer")
        with self.assertRaises(ValueError):
            normalize_streamer("https://example.com/example_streamer")

    def test_streamer_breaks_tie_but_not_game_priority(self) -> None:
        client = self.client()
        preferred = SimpleNamespace(game="other-game", _login="example_streamer")
        ordinary = SimpleNamespace(game="other-game", _login="ordinary")
        higher_game = SimpleNamespace(game="priority-game", _login="ordinary")
        self.assertLess(client.get_priority(preferred), client.get_priority(ordinary))
        self.assertLess(client.get_priority(higher_game), client.get_priority(preferred))

    def test_idle_streamer_never_displaces_drop_or_badge_farming(self) -> None:
        client = self.client()
        current = SimpleNamespace(game="priority-game", _login="ordinary", online=True)
        idle = SimpleNamespace(game=None, _login="example_streamer", online=True)
        client.watching_channel = SimpleNamespace(get_with_default=lambda _default: current)
        client.can_watch = lambda channel: channel is current
        self.assertFalse(client.should_idle_switch(idle))

    def test_drop_channel_displaces_idle_streamer(self) -> None:
        client = self.client()
        idle = SimpleNamespace(game=None, _login="example_streamer", online=True)
        drop_channel = SimpleNamespace(
            game="priority-game", _login="drop_channel", online=True, acl_based=False
        )
        client.watching_channel = SimpleNamespace(get_with_default=lambda _default: idle)
        client.can_watch = lambda channel: channel is drop_channel
        self.assertTrue(client.should_switch(drop_channel))

    def test_offline_preferred_streamer_is_not_an_idle_candidate(self) -> None:
        client = self.client()
        offline = SimpleNamespace(_login="example_streamer", online=False)
        self.assertFalse(client.can_idle_watch(offline))
        self.assertFalse(client.should_idle_switch(offline))

    def test_watched_streamer_drop_change_requests_failover(self) -> None:
        client = self.client()
        channel = SimpleNamespace(name="ExampleStreamer", display=Mock())
        before = SimpleNamespace(game="priority-game", drops_enabled=True)
        after = SimpleNamespace(game="priority-game", drops_enabled=False)
        client.watching_channel = SimpleNamespace(get_with_default=lambda _default: channel)
        client.can_watch = Mock(return_value=False)
        client.can_idle_watch = Mock(return_value=True)
        client.change_state = Mock()
        client.print = Mock()
        client.on_channel_update(channel, before, after)
        client.change_state.assert_called_once_with(State.CHANNEL_SWITCH)

    async def test_resolves_configured_streamer_channels(self) -> None:
        client = self.client()
        client.gui = SimpleNamespace(channels=SimpleNamespace())
        client.gql_request = AsyncMock(return_value=[{
            "data": {"user": {"id": "123", "login": "example_streamer", "displayName": "Example_Streamer"}}
        }, {"data": {"user": None}}])
        client.bulk_check_online = AsyncMock()
        channels = await client.get_streamer_channels()
        self.assertEqual([channel._login for channel in channels], ["example_streamer"])
        client.bulk_check_online.assert_awaited_once_with(channels)

    async def test_claims_available_channel_points_bonus(self) -> None:
        twitch = SimpleNamespace(
            gui=SimpleNamespace(channels=SimpleNamespace()),
            gql_request=AsyncMock(return_value={"data": {"community": {"channel": {
                "id": "123", "self": {"communityPoints": {
                    "availableClaim": {"id": "claim-1"}
                }}
            }}}}),
            claim_points=AsyncMock(),
            print=lambda _message: None,
        )
        channel = Channel(twitch, id=123, login="example_streamer")
        self.assertTrue(await channel.claim_bonus())
        twitch.claim_points.assert_awaited_once_with("123", "claim-1")

    def test_channel_snapshot_distinguishes_drops_tag_from_earnable_drop(self) -> None:
        manager = SimpleNamespace(_twitch=SimpleNamespace(can_watch=Mock(return_value=False)))
        channel = SimpleNamespace(
            iid="1", name="idle", online=True, pending_online=False, game="Other",
            viewers=10, drops_enabled=True, acl_based=False,
        )

        snapshot = TUIChannels(manager)._snapshot(channel)

        self.assertTrue(snapshot.drops)
        self.assertFalse(snapshot.eligible)


if __name__ == "__main__":
    unittest.main()
