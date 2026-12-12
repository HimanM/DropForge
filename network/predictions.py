from __future__ import annotations

import asyncio
import logging
from datetime import datetime, timezone
from time import time
from typing import Any, TYPE_CHECKING

import aiohttp

from core.constants import GQL_QUERIES, ClientType
from core.utils import CHARS_HEX_LOWER, create_nonce, timestamp
from models.prediction import RISK_LABELS, PredictionOutcome, PredictionState, conservative_underdog

if TYPE_CHECKING:
    from models.channel import Channel
    from network.twitch import Twitch


logger = logging.getLogger("TwitchDrops.predictions")

PREDICTION_RESTRICTED_COUNTRIES = {
    "DK", "KR", "LU", "NL", "PH", "PL", "SG", "SE", "TR",
}
PREDICTION_CONDITIONAL_COUNTRIES = {"AU", "BR"}
LOCATION_URL = "https://ipwho.is/"

PREDICTION_QUERY = """
query DropForgePrediction($login: String!) {
  channel(name: $login) {
    id
    self { communityPoints { balance } }
    activePredictionEvents { ...DropForgePredictionEvent }
    lockedPredictionEvents { ...DropForgePredictionEvent }
  }
  currentUser { predictionsSettings { hasAcceptedTOS } }
}
fragment DropForgePredictionEvent on PredictionEvent {
  id status title createdAt predictionWindowSeconds
  outcomes { id title color totalPoints totalUsers }
  winningOutcome { id }
  self { prediction { points outcome { id } result pointsWon } }
}
"""


class PredictionUnavailable(RuntimeError):
    pass


def prediction_region_status(country_code: str, region_code: str = "") -> str:
    country_code = country_code.upper()
    region_code = region_code.upper()
    if country_code in PREDICTION_RESTRICTED_COUNTRIES or (
        country_code == "CA" and region_code == "QC"
    ):
        return "RESTRICTED"
    if country_code in PREDICTION_CONDITIONAL_COUNTRIES:
        return "CONDITIONAL"
    return "AVAILABLE" if country_code else "UNKNOWN"


class PredictionEngine:
    RETRY_DELAYS = (2, 4, 8, 16, 32)
    CIRCUIT_SECONDS = 15 * 60

    def __init__(self, twitch: Twitch) -> None:
        self._twitch = twitch
        self.states: dict[int, PredictionState] = {}
        self._decision_tasks: dict[int, asyncio.Task[None]] = {}
        self._sync_tasks: dict[int, asyncio.Task[None]] = {}
        self._circuit_until: dict[int, float] = {}
        self._claimed_point_ids: set[str] = set()
        self._request_lock = asyncio.Lock()
        self._location_lock = asyncio.Lock()
        self._location_loaded = False
        self._request_profile = {
            "request_ip": "",
            "request_location": "",
            "betting_availability": "UNKNOWN",
        }

    @property
    def enabled(self) -> bool:
        return bool(getattr(self._twitch.settings, "streamers", []))

    def snapshot(self) -> list[dict[str, Any]]:
        order = {
            login: index
            for index, login in enumerate(getattr(self._twitch.settings, "streamers", []))
        }
        return [
            state.as_dict()
            for state in sorted(
                self.states.values(), key=lambda state: order.get(state.channel.lower(), len(order))
            )
        ]

    def _publish(self) -> None:
        update = getattr(self._twitch.gui, "update_predictions", None)
        if update is not None:
            update(self.snapshot())

    def register_channels(self, channels: list[Channel]) -> None:
        self._twitch.sync_prediction_user_topics()
        if not self.enabled:
            self.clear()
            return
        configured = set(getattr(self._twitch.settings, "streamers", []))
        current_ids: set[int] = set()
        for channel in channels:
            if channel._login.lower() not in configured:
                continue
            current_ids.add(channel.id)
            state = self.states.setdefault(
                channel.id,
                PredictionState(channel_id=channel.id, channel=channel._login.lower()),
            )
            self._apply_request_profile(state)
            if channel.online and channel.id not in self._sync_tasks:
                task = asyncio.create_task(self._sync_with_retry(channel.id))
                self._sync_tasks[channel.id] = task
                task.add_done_callback(
                    lambda done, channel_id=channel.id: self._remove_task(
                        self._sync_tasks, channel_id, done
                    )
                )
        for channel_id in set(self.states).difference(current_ids):
            self._cancel_channel(channel_id)
            del self.states[channel_id]
        self._publish()

    def clear(self) -> None:
        for task in (*self._decision_tasks.values(), *self._sync_tasks.values()):
            task.cancel()
        self._decision_tasks.clear()
        self._sync_tasks.clear()
        self.states.clear()
        self._publish()

    def stop(self) -> None:
        self.clear()

    def _cancel_channel(self, channel_id: int) -> None:
        for tasks in (self._decision_tasks, self._sync_tasks):
            task = tasks.pop(channel_id, None)
            if task is not None:
                task.cancel()
        self._circuit_until.pop(channel_id, None)

    @staticmethod
    def _remove_task(
        tasks: dict[int, asyncio.Task[None]], channel_id: int, done: asyncio.Task[None]
    ) -> None:
        if tasks.get(channel_id) is done:
            tasks.pop(channel_id, None)

    def settings_changed(self) -> None:
        for task in self._decision_tasks.values():
            task.cancel()
        self._decision_tasks.clear()
        for state in self.states.values():
            if state.status == "ACTIVE" and not state.stake:
                self._schedule(state)
        self._publish()

    def _apply_request_profile(self, state: PredictionState) -> None:
        state.request_ip = self._request_profile["request_ip"]
        state.request_location = self._request_profile["request_location"]
        state.betting_availability = self._request_profile["betting_availability"]

    async def _load_request_profile(self) -> None:
        if self._location_loaded:
            return
        async with self._location_lock:
            if self._location_loaded:
                return
            self._location_loaded = True
            try:
                session = await self._twitch.get_session()
                proxy = str(self._twitch.settings.proxy) or None
                async with session.get(
                    LOCATION_URL,
                    proxy=proxy,
                    timeout=aiohttp.ClientTimeout(total=8),
                ) as response:
                    payload = await response.json()
                if response.status != 200 or not payload.get("success"):
                    return
                country = str(payload.get("country") or "")
                country_code = str(payload.get("country_code") or "")
                region = str(payload.get("region") or "")
                region_code = str(payload.get("region_code") or "")
                location = ", ".join(part for part in (region, country) if part)
                self._request_profile.update(
                    request_ip=str(payload.get("ip") or ""),
                    request_location=location or country_code,
                    betting_availability=prediction_region_status(
                        country_code, region_code
                    ),
                )
            except (aiohttp.ClientError, asyncio.TimeoutError, ValueError, TypeError):
                logger.debug("Could not determine the Twitch request location", exc_info=True)
            for state in self.states.values():
                self._apply_request_profile(state)
            self._publish()

    def _mark_region_restricted(self) -> None:
        self._request_profile["betting_availability"] = "RESTRICTED"
        for state in self.states.values():
            self._apply_request_profile(state)

    async def _gql_once(self, operation: dict[str, Any], *, timeout: float = 15) -> dict[str, Any]:
        async with self._request_lock:
            auth = await self._twitch.get_auth()
            integrity = await auth.get_integrity_token()
            if self._twitch._client_type is ClientType.WEB and (
                not integrity or auth.integrity_expires_at <= time()
            ):
                raise PredictionUnavailable("Twitch browser integrity is unavailable.")
            headers = auth.headers(
                user_agent=auth.integrity_user_agent or self._twitch._client_type.USER_AGENT,
                gql=True,
            )
            session = await self._twitch.get_session()
            proxy = str(self._twitch.settings.proxy) or None
            async with session.post(
                "https://gql.twitch.tv/gql",
                json=operation,
                headers=headers,
                proxy=proxy,
                timeout=aiohttp.ClientTimeout(total=timeout),
            ) as response:
                payload = await response.json()
            if response.status != 200:
                raise PredictionUnavailable(f"Twitch prediction request returned HTTP {response.status}.")
            errors = payload.get("errors", [])
            if errors:
                if any(
                    error.get("extensions", {}).get("code") == "REGION_LOCKED"
                    or "REGION_LOCKED" in str(error.get("message", ""))
                    for error in errors
                ):
                    self._mark_region_restricted()
                    raise PredictionUnavailable("REGION_LOCKED")
                if any(
                    error.get("message") == "failed integrity check"
                    or error.get("extensions", {}).get("code") == "IntegrityCheckFailed"
                    for error in errors
                ):
                    await auth.get_integrity_token(force_refresh=True)
                message = errors[0].get("message", "Twitch rejected the prediction request.")
                raise PredictionUnavailable(message)
            return payload

    async def _sync_with_retry(self, channel_id: int) -> None:
        state = self.states.get(channel_id)
        if state is None:
            return
        await self._load_request_profile()
        circuit_until = self._circuit_until.get(channel_id, 0)
        if time() < circuit_until:
            state.circuit_until = datetime.fromtimestamp(
                circuit_until, timezone.utc
            ).isoformat()
            state.last_error = "Prediction requests are cooling down after repeated failures."
            self._publish()
            return
        error = ""
        for delay in (0, *self.RETRY_DELAYS):
            if delay:
                await asyncio.sleep(delay)
            try:
                await self._sync(channel_id)
                self._circuit_until.pop(channel_id, None)
                return
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                error = str(exc)
                state.last_error = error
                self._publish()
        self._circuit_until[channel_id] = time() + self.CIRCUIT_SECONDS
        state.last_error = f"Prediction requests paused after five failures: {error}"
        state.circuit_until = datetime.fromtimestamp(
            self._circuit_until[channel_id], timezone.utc
        ).isoformat()
        self._twitch.print(state.last_error)
        self._publish()

    async def _sync(self, channel_id: int) -> None:
        state = self.states[channel_id]
        payload = await self._gql_once(
            {"operationName": "DropForgePrediction", "query": PREDICTION_QUERY, "variables": {"login": state.channel}}
        )
        data = payload.get("data") or {}
        channel = data.get("channel") or {}
        points = ((channel.get("self") or {}).get("communityPoints") or {}).get("balance")
        state.balance = int(points) if points is not None else state.balance
        prediction_settings = ((data.get("currentUser") or {}).get("predictionsSettings") or {})
        accepted = prediction_settings.get("hasAcceptedTOS")
        state.tos_accepted = bool(accepted) if accepted is not None else state.tos_accepted
        events = (channel.get("activePredictionEvents") or []) + (channel.get("lockedPredictionEvents") or [])
        if events:
            self._apply_event(state, events[0], graphql=True)
        else:
            task = self._decision_tasks.pop(channel_id, None)
            if task is not None:
                task.cancel()
            state.status = "IDLE"
            state.decision = "Waiting for an open prediction."
        state.last_error = ""
        state.circuit_until = ""
        state.updated_at = datetime.now(timezone.utc).isoformat()
        self._publish()

    @staticmethod
    def _outcomes(event: dict[str, Any], *, graphql: bool) -> list[PredictionOutcome]:
        point_key = "totalPoints" if graphql else "total_points"
        user_key = "totalUsers" if graphql else "total_users"
        return [
            PredictionOutcome(
                id=str(outcome.get("id", "")),
                title=str(outcome.get("title", "")),
                color=str(outcome.get("color", "BLUE")),
                points=int(outcome.get(point_key) or 0),
                users=int(outcome.get(user_key) or 0),
            )
            for outcome in event.get("outcomes", [])
            if outcome.get("id")
        ]

    def _apply_event(self, state: PredictionState, event: dict[str, Any], *, graphql: bool = False) -> None:
        event_id = str(event.get("id", ""))
        if not event_id:
            return
        changed_event = state.event_id != event_id
        previous_status = state.status
        state.event_id = event_id
        state.title = str(event.get("title", state.title))
        state.status = str(event.get("status", state.status)).upper()
        state.created_at = str(event.get("createdAt" if graphql else "created_at", state.created_at))
        state.window_seconds = int(
            event.get("predictionWindowSeconds" if graphql else "prediction_window_seconds")
            or state.window_seconds
        )
        outcomes = self._outcomes(event, graphql=graphql)
        if outcomes:
            state.outcomes = outcomes
        if changed_event:
            state.picked_outcome_id = ""
            state.stake = 0
            state.result = ""
            state.points_won = None
            state.winning_outcome_id = ""
            state.suggested_outcome_id = ""
            state.suggested_outcome_title = ""
            state.suggested_stake = 0
            state.suggested_edge = 0.0
            state.suggested_fallback = False
            state.last_error = ""
            state.decision = "Collecting prediction pool data."
            self._twitch.print(
                f"Prediction opened on {state.channel}: {state.title} "
                f"({state.window_seconds}s)."
            )
        if graphql:
            state.winning_outcome_id = str((event.get("winningOutcome") or {}).get("id", ""))
            own = ((event.get("self") or {}).get("prediction") or {})
            if own:
                state.stake = int(own.get("points") or 0)
                state.picked_outcome_id = str((own.get("outcome") or {}).get("id", ""))
                state.result = str(own.get("result") or "")
                state.points_won = own.get("pointsWon")
                state.last_error = ""
        else:
            state.winning_outcome_id = str(
                event.get("winning_outcome_id") or state.winning_outcome_id
            )
        state.updated_at = datetime.now(timezone.utc).isoformat()
        if state.status == "ACTIVE" and not state.stake:
            self._schedule(state)
            self._preview(state)
        else:
            task = self._decision_tasks.pop(state.channel_id, None)
            if task is not None:
                task.cancel()
            state.scheduled_at = ""
            if state.status in {"LOCKED", "RESOLVE_PENDING", "CANCEL_PENDING"}:
                state.decision = (
                    f"Twitch confirmed a {state.stake:,}-point prediction. Waiting for the result."
                    if state.stake
                    else "Submissions are closed. Waiting for the result."
                )
            elif state.status == "CANCELED":
                state.result = "REFUND" if state.stake else "CANCELED"
                state.decision = "Prediction canceled. Twitch refunds any submitted stake automatically."
            elif state.status == "RESOLVED":
                if state.picked_outcome_id and state.winning_outcome_id:
                    state.result = (
                        "WIN" if state.picked_outcome_id == state.winning_outcome_id else "LOSE"
                    )
                state.decision = (
                    f"Prediction resolved: {state.result.lower()}."
                    if state.result else "Prediction resolved."
                )
        if not changed_event and state.status != previous_status:
            self._twitch.print(
                f"Prediction on {state.channel} changed to {state.status.lower()}."
            )

    def _schedule(self, state: PredictionState) -> None:
        current = self._decision_tasks.get(state.channel_id)
        if current is not None and not current.done():
            return
        try:
            created = timestamp(state.created_at).timestamp()
        except (TypeError, ValueError):
            created = time()
        settings = self._twitch.settings.predictions
        closes = created + state.window_seconds
        if state.window_seconds <= int(settings["short_window_seconds"]):
            target = closes - int(settings["short_lead_seconds"])
        else:
            target = created + min(int(settings["long_delay_seconds"]), state.window_seconds / 4)
            long_lead = int(settings["long_lead_seconds"])
            if long_lead:
                target = max(target, closes - long_lead)
        state.closes_at = datetime.fromtimestamp(closes, timezone.utc).isoformat()
        state.scheduled_at = datetime.fromtimestamp(max(time(), target), timezone.utc).isoformat()
        task = asyncio.create_task(self._decide_at(state.channel_id, max(0, target - time())))
        self._decision_tasks[state.channel_id] = task
        task.add_done_callback(
            lambda done, channel_id=state.channel_id: self._remove_task(
                self._decision_tasks, channel_id, done
            )
        )

    def _preview(self, state: PredictionState):
        decision = conservative_underdog(
            state.outcomes, state.balance or 0, self._twitch.settings.predictions
        )
        state.suggested_outcome_id = decision.outcome_id
        state.suggested_outcome_title = decision.outcome_title
        state.suggested_stake = decision.amount
        state.suggested_edge = decision.edge
        state.suggested_fallback = decision.fallback
        if state.tos_accepted is False:
            state.decision = "Betting blocked: accept Twitch's Prediction Terms on Twitch first."
        elif not decision.outcome_id:
            state.decision = decision.reason
        else:
            risk = RISK_LABELS[int(self._twitch.settings.predictions["risk_level"])]
            state.decision = (
                f"{risk} underdog fallback: {decision.amount:,} points on "
                f"{decision.outcome_title} ({decision.edge:.1%} conservative edge)."
                if decision.fallback
                else f"{risk} plan: {decision.amount:,} points on {decision.outcome_title} "
                f"({decision.edge:.1%} conservative edge)."
            )
        return decision

    async def _decide_at(self, channel_id: int, delay: float) -> None:
        await asyncio.sleep(delay)
        state = self.states.get(channel_id)
        if state is None or state.status != "ACTIVE" or state.stake:
            return
        if state.balance is None or state.tos_accepted is None:
            try:
                await self._sync(channel_id)
            except Exception as exc:
                state.last_error = str(exc)
                self._publish()
                return
        if state.status != "ACTIVE":
            return
        if state.tos_accepted is False:
            state.decision = "Accept Twitch's Prediction Terms before enabling automatic predictions."
            self._publish()
            self._twitch.print(f"Prediction skipped on {state.channel}: {state.decision}")
            return
        decision = self._preview(state)
        self._publish()
        if not decision.outcome_id:
            self._twitch.print(f"Prediction skipped on {state.channel}: {decision.reason}")
            return
        if not self._twitch.settings.predictions["auto_bet"]:
            state.decision = (
                f"Automatic betting is off. Suggested {decision.amount:,} points on "
                f"{decision.outcome_title} ({decision.edge:.1%} edge)."
            )
            self._publish()
            return
        if self._twitch.settings.predictions["dry_run"]:
            state.decision = (
                f"Dry run: would predict {decision.amount:,} points on "
                f"{decision.outcome_title} ({decision.edge:.1%} edge)."
            )
            self._twitch.print(f"Prediction dry run on {state.channel}: {state.decision}")
            self._publish()
            return
        if state.betting_availability == "RESTRICTED":
            state.decision = (
                "Betting is unavailable from this request location"
                + (f" ({state.request_location})." if state.request_location else ".")
            )
            self._twitch.print(f"Prediction skipped on {state.channel}: {state.decision}")
            self._publish()
            return
        await self._place(state, decision.outcome_id, decision.outcome_title, decision.amount)

    async def _place(self, state: PredictionState, outcome_id: str, title: str, amount: int) -> None:
        transaction_id = create_nonce(CHARS_HEX_LOWER, 32)
        operation = GQL_QUERIES["MakePrediction"].with_variables({
            "input": {
                "eventID": state.event_id,
                "outcomeID": outcome_id,
                "points": amount,
                "transactionID": transaction_id,
            }
        })
        try:
            payload = await self._gql_once(operation, timeout=12)
        except (asyncio.TimeoutError, aiohttp.ClientError) as exc:
            # An uncertain send is reconciled before any same-ID retry can happen.
            try:
                await self._sync(state.channel_id)
            except Exception:
                state.last_error = f"Prediction placement is ambiguous: {exc}"
                state.decision = "Placement paused to avoid spending points twice."
                self._publish()
                return
            if state.stake:
                return
            try:
                payload = await self._gql_once(operation, timeout=12)
            except Exception as retry_exc:
                state.last_error = str(retry_exc)
                state.decision = "Twitch did not confirm the prediction."
                self._publish()
                return
        except Exception as exc:
            if "REGION_LOCKED" in str(exc):
                self._mark_region_restricted()
            state.last_error = str(exc)
            state.decision = "Twitch rejected the prediction request."
            self._publish()
            return
        result = ((payload.get("data") or {}).get("makePrediction") or {})
        error = result.get("error") or {}
        prediction = result.get("prediction") or {}
        if error.get("code") or not prediction:
            code = str(error.get("code") or "")
            if code == "REGION_LOCKED":
                self._mark_region_restricted()
            state.last_error = code or "Twitch returned no prediction confirmation."
            state.decision = "Twitch rejected the prediction request."
            self._publish()
            return
        state.picked_outcome_id = outcome_id
        state.stake = int(prediction.get("points") or amount)
        state.last_error = ""
        state.decision = f"Predicted {state.stake:,} points on {title}."
        if state.balance is not None:
            state.balance = max(0, state.balance - state.stake)
        self._twitch.print(f"Prediction placed on {state.channel}: {state.decision}")
        self._publish()

    async def process_channel(self, channel_id: int, message: dict[str, Any]) -> None:
        state = self.states.get(channel_id)
        event = (message.get("data") or {}).get("event")
        if state is None or not isinstance(event, dict):
            return
        self._apply_event(state, event)
        self._publish()

    async def process_user(self, _user_id: int, message: dict[str, Any]) -> None:
        data = message.get("data") or {}
        prediction = data.get("prediction") or {}
        event_id = str(prediction.get("event_id", ""))
        state = next((item for item in self.states.values() if item.event_id == event_id), None)
        if state is None:
            return
        if message.get("type") == "prediction-made":
            previous_stake = state.stake
            state.picked_outcome_id = str(prediction.get("outcome_id", state.picked_outcome_id))
            state.stake = int(prediction.get("points") or state.stake)
            state.last_error = ""
            state.decision = f"Twitch confirmed a {state.stake:,}-point prediction."
            if not previous_stake and state.stake:
                self._twitch.print(
                    f"Prediction confirmed on {state.channel}: {state.decision}"
                )
        elif message.get("type") == "prediction-result":
            state.last_error = ""
            result = prediction.get("result") or {}
            state.result = str(result.get("type", ""))
            state.points_won = result.get("points_won")
            state.decision = f"Prediction result: {state.result.lower() or 'resolved'}."
            self._twitch.print(
                f"Prediction result on {state.channel}: "
                f"{state.result.lower() or 'resolved'}"
                + (f" ({int(state.points_won):,} points)." if state.points_won is not None else ".")
            )
        state.updated_at = datetime.now(timezone.utc).isoformat()
        self._publish()

    async def process_points(self, _user_id: int, message: dict[str, Any]) -> None:
        data = message.get("data") or {}
        message_type = str(message.get("type", ""))
        if message_type == "claim-available":
            claim = data.get("claim") or {}
            claim_id = str(claim.get("id", ""))
            try:
                channel_id = int(claim["channel_id"])
            except (KeyError, TypeError, ValueError):
                return
            if not claim_id or claim_id in self._claimed_point_ids:
                return
            self._claimed_point_ids.add(claim_id)
            try:
                await self._twitch.claim_points(channel_id, claim_id)
            except Exception:
                self._claimed_point_ids.discard(claim_id)
                logger.debug("Channel points bonus claim failed", exc_info=True)
                return
            state = self.states.get(channel_id)
            channel = state.channel if state is not None else str(channel_id)
            self._twitch.print(f"Claimed channel points bonus on {channel}.")
            return
        balance = data.get("balance") or {}
        try:
            channel_id = int(balance["channel_id"])
            value = int(balance["balance"])
        except (KeyError, TypeError, ValueError):
            return
        state = self.states.get(channel_id)
        if state is not None:
            state.balance = value
            state.updated_at = datetime.now(timezone.utc).isoformat()
            if message_type == "points-earned":
                gain = data.get("point_gain") or {}
                amount = int(gain.get("total_points") or 0)
                reason = str(gain.get("reason_code") or "watching").replace("_", " ").lower()
                if amount:
                    self._twitch.print(
                        f"Earned {amount:,} channel points on {state.channel} ({reason}); "
                        f"balance {value:,}."
                    )
            self._publish()

    def observe_balance(self, channel_id: int, balance: int | None) -> None:
        state = self.states.get(channel_id)
        if state is not None and balance is not None:
            state.balance = int(balance)
            state.updated_at = datetime.now(timezone.utc).isoformat()
            self._publish()
