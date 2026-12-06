import unittest
from types import SimpleNamespace
from unittest.mock import AsyncMock

from core.settings import normalize_streamer
from network.twitch import Twitch
from models.channel import Channel


class StreamerPriorityTests(unittest.IsolatedAsyncioTestCase):
    def client(self) -> Twitch:
        client = Twitch.__new__(Twitch)
        client.settings = SimpleNamespace(streamers=["example_streamer", "second"])
        client.wanted_games = ["priority-game", "other-game"]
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

    def test_idle_streamer_never_displaces_drop_farming(self) -> None:
        client = self.client()
        current = SimpleNamespace(game="priority-game", _login="ordinary", online=True)
        idle = SimpleNamespace(game=None, _login="example_streamer", online=True)
        client.watching_channel = SimpleNamespace(get_with_default=lambda _default: current)
        client.can_watch = lambda channel: channel is current
        self.assertFalse(client.should_idle_switch(idle))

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


if __name__ == "__main__":
    unittest.main()
