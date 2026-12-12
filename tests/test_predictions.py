import asyncio
import unittest
from datetime import datetime, timezone
from time import time
from types import SimpleNamespace
from unittest.mock import AsyncMock, Mock

from core.settings import default_settings, validate_prediction_settings
from models.prediction import PredictionOutcome, conservative_underdog
from models.prediction import PredictionState
from network.predictions import PredictionEngine, prediction_region_status
from core.utils import timestamp


class PredictionDecisionTests(unittest.TestCase):
    def setUp(self) -> None:
        self.settings = dict(default_settings["predictions"])
        self.outcomes = [
            PredictionOutcome("underdog", "Underdog", points=2_000, users=20),
            PredictionOutcome("favorite", "Favorite", points=8_000, users=30),
        ]

    def test_sizes_from_edge_inside_limits(self) -> None:
        decision = conservative_underdog(self.outcomes, 10_000, self.settings)
        self.assertEqual(decision.outcome_id, "underdog")
        self.assertGreaterEqual(decision.amount, 10)
        self.assertLessEqual(decision.amount, self.settings["max_stake"])
        self.assertLessEqual(decision.amount, 10_000 - self.settings["reserve"])

    def test_caps_at_user_maximum(self) -> None:
        self.settings["max_stake"] = 100
        decision = conservative_underdog(self.outcomes, 10_000, self.settings)
        self.assertEqual(decision.amount, 100)

    def test_skips_instead_of_forcing_unsafe_minimum(self) -> None:
        self.settings["min_stake"] = 500
        decision = conservative_underdog(self.outcomes, 10_000, self.settings)
        self.assertFalse(decision.outcome_id)
        self.assertIn("below", decision.reason)

    def test_risk_levels_scale_only_positive_edge_bets(self) -> None:
        outcomes = [
            PredictionOutcome("win", "win :D", points=3_700, users=8),
            PredictionOutcome("loss", "loss D:", points=4_160, users=4),
        ]
        self.settings.update(
            reserve=0, min_users=2, min_pool=200, edge_percent=0, max_stake=1_000
        )
        decisions = []
        for risk_level in range(3):
            self.settings["risk_level"] = risk_level
            decisions.append(conservative_underdog(outcomes, 700, self.settings))

        self.assertFalse(decisions[0].outcome_id)
        self.assertFalse(decisions[1].outcome_id)
        self.assertEqual(decisions[2].outcome_id, "win")
        self.assertGreaterEqual(decisions[2].amount, 10)

    def test_underdog_fallback_uses_small_risk_sized_stake(self) -> None:
        self.settings.update(
            always_bet_underdog=True,
            reserve=50_000,
            max_stake=10_000,
            risk_level=0,
        )
        outcomes = [
            PredictionOutcome("underdog", "Underdog", points=4_900, users=49),
            PredictionOutcome("favorite", "Favorite", points=5_100, users=51),
        ]

        decision = conservative_underdog(outcomes, 100_000, self.settings)

        self.assertEqual(decision.outcome_id, "underdog")
        self.assertEqual(decision.amount, 100)
        self.assertIn("fallback", decision.reason.lower())

    def test_underdog_fallback_keeps_liquidity_gate(self) -> None:
        self.settings.update(always_bet_underdog=True, min_users=1_000)
        decision = conservative_underdog(self.outcomes, 10_000, self.settings)
        self.assertFalse(decision.outcome_id)
        self.assertIn("participants", decision.reason)

    def test_single_participant_fallback_bets_minimum_on_empty_outcome(self) -> None:
        self.settings.update(min_users=1, min_stake=-1, min_pool=2_000)
        outcomes = [
            PredictionOutcome("occupied", "Occupied", points=1, users=1),
            PredictionOutcome("empty", "Empty", points=0, users=0),
        ]

        decision = conservative_underdog(outcomes, 10_000, self.settings)

        self.assertEqual(decision.outcome_id, "empty")
        self.assertEqual(decision.amount, 10)
        self.assertTrue(decision.fallback)

    def test_single_participant_fallback_chooses_only_an_empty_outcome(self) -> None:
        self.settings.update(min_users=1, min_stake=25)
        outcomes = [
            PredictionOutcome("occupied", "Occupied", points=10, users=1),
            PredictionOutcome("empty-a", "Empty A"),
            PredictionOutcome("empty-b", "Empty B"),
        ]

        decision = conservative_underdog(outcomes, 10_000, self.settings)

        self.assertIn(decision.outcome_id, {"empty-a", "empty-b"})
        self.assertEqual(decision.amount, 25)

    def test_validation_accepts_one_participant_minimum(self) -> None:
        self.settings["min_users"] = 1
        self.assertEqual(validate_prediction_settings(self.settings)["min_users"], 1)

    def test_prediction_region_status_matches_twitch_restrictions(self) -> None:
        self.assertEqual(prediction_region_status("SG"), "RESTRICTED")
        self.assertEqual(prediction_region_status("CA", "QC"), "RESTRICTED")
        self.assertEqual(prediction_region_status("AU"), "CONDITIONAL")
        self.assertEqual(prediction_region_status("LK"), "AVAILABLE")
        self.assertEqual(prediction_region_status(""), "UNKNOWN")

    def test_validation_rejects_inverted_limits(self) -> None:
        self.settings.update(min_stake=1_001, max_stake=1_000)
        with self.assertRaisesRegex(ValueError, "cannot exceed"):
            validate_prediction_settings(self.settings)

    def test_validation_rejects_unknown_risk_level(self) -> None:
        self.settings["risk_level"] = 3
        with self.assertRaisesRegex(ValueError, "risk_level"):
            validate_prediction_settings(self.settings)

    def test_existing_prediction_is_restored_without_duplicate_bet(self) -> None:
        twitch = SimpleNamespace(
            settings=SimpleNamespace(streamers=["caster"], predictions=self.settings),
            gui=SimpleNamespace(update_predictions=Mock()),
            print=Mock(),
        )
        engine = PredictionEngine(twitch)
        engine._schedule = Mock()
        state = PredictionState(channel_id=7, channel="caster")
        engine._apply_event(state, {
            "id": "event", "title": "Winner?", "status": "ACTIVE",
            "createdAt": "2026-12-07T00:00:00Z", "predictionWindowSeconds": 300,
            "outcomes": [{"id": "one", "title": "One", "totalPoints": 100, "totalUsers": 10}],
            "self": {"prediction": {"points": 75, "outcome": {"id": "one"}}},
        }, graphql=True)
        self.assertEqual(state.stake, 75)
        self.assertEqual(state.picked_outcome_id, "one")

    def test_twitch_nanosecond_timestamp_is_parsed(self) -> None:
        value = timestamp("2026-12-07T05:15:49.80426663Z")
        self.assertEqual(value.tzinfo, timezone.utc)
        self.assertEqual(value.microsecond, 804266)

    def test_twitch_variable_fractional_timestamps_are_parsed(self) -> None:
        cases = [
            ("2026-08-11T18:23:34.21+00:00", 210000),
            ("2026-08-11T18:23:34.2Z", 200000),
            ("2026-08-11T18:23:34.1234+00:00", 123400),
            ("2026-08-11T18:23:34.12345Z", 123450),
            ("2026-08-11T18:23:34.21+0000", 210000),
            ("2026-08-11T18:23:34.21", 210000),
        ]
        for raw, expected_us in cases:
            with self.subTest(raw=raw):
                value = timestamp(raw)
                self.assertEqual(value.tzinfo, timezone.utc)
                self.assertEqual(value.microsecond, expected_us)

    def test_active_event_publishes_a_live_plan_before_close(self) -> None:
        twitch = SimpleNamespace(
            settings=SimpleNamespace(streamers=["caster"], predictions=self.settings),
            gui=SimpleNamespace(update_predictions=Mock()),
            print=Mock(),
        )
        engine = PredictionEngine(twitch)
        engine._schedule = Mock()
        state = PredictionState(channel_id=7, channel="caster", balance=10_000, tos_accepted=True)
        engine._apply_event(state, {
            "id": "event", "title": "Winner?", "status": "ACTIVE",
            "created_at": "2026-12-07T00:00:00.12345678Z", "prediction_window_seconds": 300,
            "outcomes": [
                {"id": "underdog", "title": "Underdog", "total_points": 2_000, "total_users": 20},
                {"id": "favorite", "title": "Favorite", "total_points": 8_000, "total_users": 30},
            ],
        })
        self.assertEqual(state.suggested_outcome_id, "underdog")
        self.assertGreater(state.suggested_stake, 0)
        self.assertIn("Conservative plan:", state.decision)

    def test_cancelled_prediction_is_reported_as_refund(self) -> None:
        twitch = SimpleNamespace(
            settings=SimpleNamespace(streamers=["caster"], predictions=self.settings),
            gui=SimpleNamespace(update_predictions=Mock()),
            print=Mock(),
        )
        engine = PredictionEngine(twitch)
        state = PredictionState(
            channel_id=7, channel="caster", event_id="event", status="LOCKED", stake=100
        )
        engine._apply_event(state, {"id": "event", "status": "CANCELED", "outcomes": []})
        self.assertEqual(state.result, "REFUND")
        self.assertIn("refund", state.decision.lower())

    def test_new_prediction_clears_previous_error(self) -> None:
        twitch = SimpleNamespace(
            settings=SimpleNamespace(streamers=["caster"], predictions=self.settings),
            gui=SimpleNamespace(update_predictions=Mock()),
            print=Mock(),
        )
        engine = PredictionEngine(twitch)
        engine._schedule = Mock()
        state = PredictionState(
            channel_id=7, channel="caster", event_id="old", last_error="Old failure"
        )
        engine._apply_event(state, {
            "id": "new", "title": "Winner?", "status": "ACTIVE",
            "created_at": "2026-12-07T00:00:00Z", "prediction_window_seconds": 300,
            "outcomes": [],
        })
        self.assertEqual(state.last_error, "")

    def test_locked_prediction_keeps_confirmed_stake_visible(self) -> None:
        twitch = SimpleNamespace(
            settings=SimpleNamespace(streamers=["caster"], predictions=self.settings),
            gui=SimpleNamespace(update_predictions=Mock()),
            print=Mock(),
        )
        engine = PredictionEngine(twitch)
        state = PredictionState(
            channel_id=7, channel="caster", event_id="event", status="ACTIVE", stake=6_136
        )
        engine._apply_event(state, {"id": "event", "status": "LOCKED", "outcomes": []})
        self.assertIn("6,136", state.decision)


class PredictionTimingTests(unittest.IsolatedAsyncioTestCase):
    async def test_long_prediction_can_wait_for_remaining_time(self) -> None:
        settings = dict(default_settings["predictions"])
        settings.update(short_window_seconds=120, long_delay_seconds=90, long_lead_seconds=60)
        twitch = SimpleNamespace(
            settings=SimpleNamespace(streamers=["caster"], predictions=settings),
            gui=SimpleNamespace(update_predictions=Mock()),
            print=Mock(),
        )
        engine = PredictionEngine(twitch)
        created = time()
        state = PredictionState(
            channel_id=7, channel="caster", status="ACTIVE",
            created_at=datetime.fromtimestamp(created, timezone.utc).isoformat(),
            window_seconds=300,
        )
        engine._schedule(state)
        scheduled = timestamp(state.scheduled_at).timestamp()
        self.assertAlmostEqual(scheduled, created + 240, delta=1)
        task = engine._decision_tasks[7]
        task.cancel()
        with self.assertRaises(asyncio.CancelledError):
            await task


class PredictionPointTests(unittest.IsolatedAsyncioTestCase):
    async def test_prediction_confirmation_clears_stale_error(self) -> None:
        settings = dict(default_settings["predictions"])
        twitch = SimpleNamespace(
            settings=SimpleNamespace(streamers=["caster"], predictions=settings),
            gui=SimpleNamespace(update_predictions=Mock()),
            print=Mock(),
        )
        engine = PredictionEngine(twitch)
        engine.states[7] = PredictionState(
            channel_id=7, channel="caster", event_id="event", last_error="Old failure"
        )
        await engine.process_user(1, {
            "type": "prediction-made",
            "data": {"prediction": {
                "event_id": "event", "outcome_id": "loss", "points": 6_136,
            }},
        })
        state = engine.states[7]
        self.assertEqual(state.last_error, "")
        self.assertEqual(state.stake, 6_136)
        twitch.print.assert_called_once()

    async def test_claim_available_is_claimed_through_gql(self) -> None:
        settings = dict(default_settings["predictions"])
        twitch = SimpleNamespace(
            settings=SimpleNamespace(streamers=["caster"], predictions=settings),
            gui=SimpleNamespace(update_predictions=Mock()),
            print=Mock(),
            claim_points=AsyncMock(),
        )
        engine = PredictionEngine(twitch)
        engine.states[7] = PredictionState(channel_id=7, channel="caster")
        await engine.process_points(1, {
            "type": "claim-available",
            "data": {"claim": {"id": "claim-1", "channel_id": "7"}},
        })
        twitch.claim_points.assert_awaited_once_with(7, "claim-1")
        twitch.print.assert_called_once_with("Claimed channel points bonus on caster.")


if __name__ == "__main__":
    unittest.main()
