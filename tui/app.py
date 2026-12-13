from __future__ import annotations

import webbrowser
from collections import abc
from typing import Any, TypeVar

from textual import events
from textual.app import App, ComposeResult, ScreenStackError
from textual.containers import Horizontal, Vertical
from textual.css.query import NoMatches
from textual.widget import Widget
from textual.widgets import Checkbox, Input, Select
from textual.widgets._button import Button
from textual.widgets._data_table import CellDoesNotExist, DataTable
from textual.widgets._footer import Footer
from textual.widgets._header import Header
from textual.widgets._label import Label
from textual.widgets._log import Log
from textual.widgets._progress_bar import ProgressBar
from textual.widgets._static import Static
from textual.widgets._tabbed_content import TabbedContent, TabPane

from core.constants import State
from tui.state import TUIState, clamp_progress, prediction_timing


_WidgetT = TypeVar("_WidgetT", bound=Widget)


class TwitchDropsTUI(App[None]):
    PRIORITY_MODE_OPTIONS = (
        ("Priority list only", "Priority list only"),
        ("Ending soonest", "Ending soonest"),
        ("Low availability first", "Low availability first"),
    )
    PREDICTION_TOGGLE_LABELS = {
        "#idle-streamer-watch": "Idle streamer watch",
        "#prediction-auto-bet": "Auto bet",
        "#prediction-always-underdog": "Underdog fallback",
        "#prediction-dry-run": "Dry run",
    }

    CSS = """
    Screen {
        layout: vertical;
        background: #101010;
        color: #f2eee9;
    }

    Header,
    Footer {
        background: #181818;
        color: #d8d3ce;
    }

    TabbedContent {
        background: #101010;
    }

    Tabs {
        background: #181818;
    }

    Tab {
        color: #a7a29d;
    }

    Tab.-active {
        color: #ff9b5a;
        text-style: bold;
    }

    Tabs .underline--bar {
        background: #e87532;
    }

    Tabs:focus .-active {
        color: #101010;
        background: #ff9b5a;
    }

    #dashboard {
        layout: vertical;
    }

    #summary-row {
        height: auto;
    }

    #settings-grid {
        height: 1fr;
    }

    .panel {
        border: round #383838;
        background: #171717;
        padding: 1;
        margin: 0 1 1 0;
        min-width: 24;
    }

    .grow {
        width: 1fr;
    }

    .stack {
        height: auto;
    }

    #progress-panel {
        min-width: 38;
    }

    .compact-panel {
        border: round #383838;
        background: #171717;
        padding: 0 1;
        margin: 0 1 1 0;
        min-width: 22;
    }

    .filter-strip,
    .action-row {
        height: auto;
        margin-bottom: 1;
    }

    #predictions {
        overflow-y: auto;
    }

    #prediction-config {
        height: auto;
        padding: 0 1;
        margin-bottom: 1;
        border: round #383838;
        background: #171717;
    }

    #prediction-actions {
        dock: bottom;
        height: 3;
        padding: 0 1;
        align-horizontal: right;
        background: #171717;
        border-top: solid #383838;
    }

    #prediction-network {
        height: auto;
        color: #b8b2ac;
        padding: 0 1;
        margin-bottom: 1;
    }

    .section-title {
        color: #ff9b5a;
        text-style: bold;
        margin-top: 1;
    }

    .prediction-row {
        height: auto;
        margin-bottom: 1;
    }

    .prediction-field {
        width: 1fr;
        height: auto;
        margin-right: 1;
    }

    .prediction-field Label {
        color: #b8b2ac;
        height: 1;
    }

    .prediction-field Input,
    .prediction-field Select {
        margin-bottom: 0;
    }

    .prediction-field Input,
    .prediction-field SelectCurrent {
        background: #242424;
        color: #f2eee9;
        border: none;
        height: 1;
        padding: 0 1;
    }

    .prediction-field Input > .input--cursor {
        background: #ff9b5a;
        color: #101010;
    }

    .prediction-field Input > .input--selection {
        background: #6b351d;
        color: #ffffff;
    }

    .prediction-field Select {
        height: 1;
    }

    .prediction-field Input:focus,
    .prediction-field Select:focus > SelectCurrent {
        background: #3a261b;
    }

    .prediction-field Input.-invalid {
        background-tint: 0%;
    }

    Screen.compact .prediction-row.timing-row {
        layout: grid;
        grid-size: 2;
        grid-gutter: 0 1;
    }

    Screen.narrow .prediction-row,
    Screen.narrow #prediction-toggles {
        layout: vertical;
    }

    Screen.narrow #prediction-toggles,
    Screen.narrow #prediction-risk-field,
    Screen.narrow .prediction-field,
    Screen.narrow #save-predictions {
        width: 1fr;
    }

    Screen.narrow .prediction-field {
        margin-right: 0;
        margin-bottom: 1;
    }

    #prediction-toggles {
        width: 3fr;
        height: auto;
    }

    #prediction-toggles Checkbox {
        width: auto;
    }

    #prediction-risk-field {
        width: 1fr;
        min-width: 20;
    }

    #filter-label {
        width: auto;
        margin-right: 1;
    }

    .filter-strip Checkbox {
        width: auto;
    }

    .action-row Button,
    .filter-strip Checkbox {
        margin-right: 1;
    }

    #drop-bar,
    #campaign-bar {
        width: 100%;
        margin-top: 1;
    }

    #dashboard-log {
        height: 1fr;
        border: round $surface;
    }

    DataTable {
        height: 1fr;
    }

    #login-actions {
        height: auto;
        margin-top: 1;
    }

    #login-actions Button {
        margin-right: 1;
    }

    Button {
        min-width: 7;
        width: auto;
        padding: 0 1;
    }

    Button:focus {
        border: tall #e87532;
    }

    #save-predictions {
        color: #101010;
        background: #e87532;
        border: none;
        height: 1;
        text-style: bold;
        min-width: 18;
        margin-top: 1;
    }

    Input,
    SelectCurrent {
        background: #202020;
        color: #f2eee9;
        border: tall #454545;
    }

    Input:focus,
    Select:focus > SelectCurrent {
        border: tall #e87532;
        background: #28221e;
    }

    Checkbox {
        color: #d8d3ce;
        margin-right: 2;
    }

    Checkbox > .toggle--button {
        color: #77716c;
        background: #202020;
    }

    Checkbox.-on > .toggle--button {
        color: #ff9b5a;
        background: #202020;
        text-style: bold;
    }

    Checkbox:focus > .toggle--label {
        color: #101010;
        background: #ff9b5a;
        text-style: bold;
    }

    Checkbox:ansi.-on > .toggle--button {
        color: ansi_yellow;
        text-style: bold not dim;
    }

    DataTable {
        background: #141414;
        color: #e6e1dc;
    }

    DataTable > .datatable--header,
    DataTable:ansi > .datatable--header {
        background: #292929;
        color: #c9c3bd;
        text-style: bold;
    }

    DataTable > .datatable--even-row {
        background: #141414;
    }

    DataTable:focus > .datatable--cursor {
        background: #3a261b;
        color: #ffffff;
        text-style: bold;
    }

    ProgressBar > .bar--bar {
        color: #e87532;
    }

    Select {
        margin-bottom: 1;
    }

    #logs-tab Log {
        height: 1fr;
    }
    """

    BINDINGS = [
        ("q", "request_quit", "Quit"),
        ("ctrl+q", "request_quit", "Quit"),
        ("ctrl+c", "request_quit", "Quit"),
        ("r", "reload", "Reload"),
        ("i", "invalidate_auth", "Invalidate Auth"),
        ("s", "switch_channel", "Switch"),
        ("b", "open_browser", "Open Browser"),
        ("c", "copy_login_url", "Copy Login URL"),
        ("p", "add_priority", "Priority"),
        ("x", "add_exclude", "Exclude"),
    ]

    def __init__(
        self,
        state: TUIState,
        *,
        on_close: abc.Callable[[], None],
        on_reload: abc.Callable[[], None],
        login_confirm: asyncio_event_setter,
        on_switch: abc.Callable[[], None],
        on_save_settings: abc.Callable[[str, str], None],
        on_add_priority_game: abc.Callable[[str], None],
        on_add_exclude_game: abc.Callable[[str], None],
        on_remove_priority_game: abc.Callable[[str], None],
        on_remove_exclude_game: abc.Callable[[str], None],
        on_move_priority_game: abc.Callable[[str, int], None],
        on_set_priority_mode: abc.Callable[[str], None],
        on_set_farm_unlinked: abc.Callable[[bool], None],
        on_set_badges_emotes: abc.Callable[[bool], None],
        on_set_auto_farm_badges: abc.Callable[[bool], None],
        on_set_skip_unfinishable_drops: abc.Callable[[bool], None],
        on_set_trust_allowed_channels: abc.Callable[[bool], None],
        on_set_idle_streamer_watch: abc.Callable[[bool], None] = lambda _value: None,
        on_set_prediction_settings: abc.Callable[[dict[str, Any]], None] = lambda _value: None,
        on_add_streamer: abc.Callable[[str], None] = lambda _value: None,
        on_remove_streamer: abc.Callable[[str], None] = lambda _value: None,
        on_move_streamer: abc.Callable[[str, int], None] = lambda _value, _offset: None,
        on_invalidate_auth: abc.Callable[[], None] = lambda: None,
        on_ready: abc.Callable[[], None] | None = None,
    ) -> None:
        super().__init__()
        self.state = state
        self._on_close = on_close
        self._on_reload = on_reload
        self._on_invalidate_auth = on_invalidate_auth
        self._login_confirm = login_confirm
        self._on_switch = on_switch
        self._on_save_settings = on_save_settings
        self._on_add_priority_game = on_add_priority_game
        self._on_add_exclude_game = on_add_exclude_game
        self._on_remove_priority_game = on_remove_priority_game
        self._on_remove_exclude_game = on_remove_exclude_game
        self._on_move_priority_game = on_move_priority_game
        self._on_add_streamer = on_add_streamer
        self._on_remove_streamer = on_remove_streamer
        self._on_move_streamer = on_move_streamer
        self._on_set_priority_mode = on_set_priority_mode
        self._on_set_farm_unlinked = on_set_farm_unlinked
        self._on_set_badges_emotes = on_set_badges_emotes
        self._on_set_auto_farm_badges = on_set_auto_farm_badges
        self._on_set_skip_unfinishable_drops = on_set_skip_unfinishable_drops
        self._on_set_trust_allowed_channels = on_set_trust_allowed_channels
        self._on_set_idle_streamer_watch = on_set_idle_streamer_watch
        self._on_set_prediction_settings = on_set_prediction_settings
        self._on_ready = on_ready or (lambda: None)
        self._ready_for_refresh = False
        self._syncing_settings = False

    def compose(self) -> ComposeResult:
        yield Header(show_clock=True)
        with TabbedContent(initial="dashboard-tab"):
            with TabPane("Dashboard", id="dashboard-tab"):
                with Vertical(id="dashboard"):
                    with Horizontal(id="summary-row"):
                        with Vertical(classes="panel grow"):
                            yield Label("Status")
                            yield Static("", id="status-text")
                            yield Static("", id="activity-text")
                            yield Label("Login")
                            yield Static("", id="login-text")
                            yield Static("", id="login-url")
                            with Horizontal(id="login-actions"):
                                yield Button("open", id="open-browser", compact=True, flat=True)
                                yield Button("copy", id="copy-url", compact=True, flat=True)
                        with Vertical(id="progress-panel", classes="panel grow"):
                            yield Label("Current drop")
                            yield Static("", id="drop-title")
                            yield Static("", id="drop-remaining")
                            yield ProgressBar(total=100, id="drop-bar")
                            yield Label("Campaign")
                            yield Static("", id="campaign-title")
                            yield ProgressBar(total=100, id="campaign-bar")
                    yield Log(id="dashboard-log", highlight=True)
            with TabPane("Campaigns", id="campaigns-tab"):
                with Vertical(id="campaigns"):
                    with Horizontal(classes="filter-strip"):
                        yield Static("show:", id="filter-label")
                        yield Checkbox("not linked", id="filter-not-linked", compact=True)
                        yield Checkbox("upcoming", id="filter-upcoming", compact=True)
                        yield Checkbox("expired", id="filter-expired", compact=True)
                        yield Checkbox("excluded", id="filter-excluded", compact=True)
                        yield Checkbox("finished", id="filter-finished", compact=True)
                    yield DataTable(id="campaigns-table")
            with TabPane("Channels", id="channels-tab"):
                yield DataTable(id="channels-table")
            with TabPane("Predictions", id="predictions-tab"):
                with Vertical(id="predictions"):
                    with Vertical(id="prediction-config"):
                        yield Label("Automation", classes="section-title")
                        with Horizontal(classes="prediction-row"):
                            with Horizontal(id="prediction-toggles"):
                                yield Checkbox("Watch streamers while idle", id="idle-streamer-watch", compact=True)
                                yield Checkbox("Automatic betting", id="prediction-auto-bet", compact=True)
                                yield Checkbox("Underdog fallback", id="prediction-always-underdog", compact=True)
                                yield Checkbox("Dry run", id="prediction-dry-run", compact=True)
                            with Vertical(classes="prediction-field", id="prediction-risk-field"):
                                yield Label("Risk profile")
                                yield Select(
                                    [("Conservative", 0), ("Balanced", 1), ("Adventurous", 2)],
                                    value=0, allow_blank=False, id="prediction-risk", compact=True,
                                )
                        yield Label("Stake limits and market checks", classes="section-title")
                        with Horizontal(classes="prediction-row"):
                            with Vertical(classes="prediction-field"):
                                yield Label("Minimum bet (-1 auto)")
                                yield Input(id="prediction-min-stake", type="integer", compact=True)
                            with Vertical(classes="prediction-field"):
                                yield Label("Maximum bet")
                                yield Input(id="prediction-max-stake", type="integer", compact=True)
                            with Vertical(classes="prediction-field"):
                                yield Label("Points reserve")
                                yield Input(id="prediction-reserve", type="integer", compact=True)
                        with Horizontal(classes="prediction-row"):
                            with Vertical(classes="prediction-field"):
                                yield Label("Minimum users")
                                yield Input(id="prediction-min-users", type="integer", compact=True)
                            with Vertical(classes="prediction-field"):
                                yield Label("Minimum pool")
                                yield Input(id="prediction-min-pool", type="integer", compact=True)
                            with Vertical(classes="prediction-field"):
                                yield Label("Required edge %")
                                yield Input(id="prediction-edge", type="number", compact=True)
                        yield Label("Bet timing", classes="section-title")
                        with Horizontal(classes="prediction-row timing-row"):
                            with Vertical(classes="prediction-field"):
                                yield Label("Short limit (sec)")
                                yield Input(id="prediction-short-window", type="integer", compact=True)
                            with Vertical(classes="prediction-field"):
                                yield Label("Short lead (sec)")
                                yield Input(id="prediction-short-lead", type="integer", compact=True)
                            with Vertical(classes="prediction-field"):
                                yield Label("Long wait (sec)")
                                yield Input(id="prediction-long-delay", type="integer", compact=True)
                            with Vertical(classes="prediction-field"):
                                yield Label("Long lead (0=off)")
                                yield Input(id="prediction-long-lead", type="integer", compact=True)
                    yield Static(
                        "Twitch request location: checking · Betting availability: unknown",
                        id="prediction-network",
                    )
                    yield DataTable(id="predictions-table")
                    with Horizontal(id="prediction-actions"):
                        yield Button("Save prediction settings", id="save-predictions", compact=True)
            with TabPane("Settings", id="settings-tab"):
                with Vertical(id="settings"):
                    yield Static("", id="settings-text")
                    with Horizontal(id="settings-grid"):
                        with Vertical(classes="compact-panel grow"):
                            yield Label("Mode")
                            yield Select([], prompt="Priority mode", id="priority-mode-select")
                            yield Checkbox(
                                "farm unlinked drops",
                                id="farm-unlinked",
                                compact=True,
                            )
                            yield Checkbox(
                                "badges and emotes",
                                id="badges-emotes",
                                compact=True,
                            )
                            yield Checkbox(
                                "auto-farm free badges when idle",
                                id="auto-farm-badges",
                                compact=True,
                            )
                            yield Checkbox(
                                "skip drops that cannot finish before expiry",
                                id="skip-unfinishable-drops", compact=True,
                            )
                            yield Checkbox(
                                "trust allowed channels",
                                id="trust-allowed-channels",
                                compact=True,
                            )
                            yield Static(
                                "Only for priority-only mode.",
                                id="farm-unlinked-note",
                            )
                            yield Label("Available game")
                            yield Select([], prompt="Select game", id="game-select")
                            with Horizontal(classes="action-row"):
                                yield Button("+ priority", id="add-priority", compact=True, flat=True)
                                yield Button("+ exclude", id="add-exclude", compact=True, flat=True)
                            yield Button("reload", id="reload", compact=True, flat=True)
                            yield Button("invalidate", id="invalidate-auth", compact=True, flat=True)
                        with Vertical(classes="compact-panel grow"):
                            yield Label("Priority")
                            yield DataTable(id="priority-table")
                            with Horizontal(classes="action-row"):
                                yield Button("bump", id="priority-up", compact=True, flat=True)
                                yield Button("demote", id="priority-down", compact=True, flat=True)
                                yield Button("remove", id="remove-priority", compact=True, flat=True)
                        with Vertical(classes="compact-panel grow"):
                            yield Label("Exclude")
                            yield DataTable(id="exclude-table")
                            yield Button("remove", id="remove-exclude", compact=True, flat=True)
                        with Vertical(classes="compact-panel grow"):
                            yield Label("Priority streamers")
                            yield Input(placeholder="example_streamer or Twitch URL", id="streamer-input")
                            yield Button("add", id="add-streamer", compact=True, flat=True)
                            yield DataTable(id="streamer-table")
                            with Horizontal(classes="action-row"):
                                yield Button("bump", id="streamer-up", compact=True, flat=True)
                                yield Button("demote", id="streamer-down", compact=True, flat=True)
                                yield Button("remove", id="remove-streamer", compact=True, flat=True)
            with TabPane("Logs", id="logs-tab"):
                yield Log(id="full-log", highlight=True)
        yield Footer()

    def on_mount(self) -> None:
        self.title = "DropForge"
        self.sub_title = "Twitch drops miner"
        self._set_responsive_classes(self.size.width)
        self._setup_tables()
        self._ready_for_refresh = True
        self.refresh_all()
        self.set_interval(1, self.refresh_prediction_timers)
        self.refresh(layout=True)
        self.call_after_refresh(self._on_ready)

    def on_resize(self, event: events.Resize) -> None:
        self._set_responsive_classes(event.size.width)

    def _set_responsive_classes(self, width: int) -> None:
        self.screen.set_class(width < 70, "narrow")
        self.screen.set_class(70 <= width < 100, "compact")

    def on_unmount(self) -> None:
        self._ready_for_refresh = False
        self._on_close()

    def _setup_tables(self) -> None:
        campaigns = self.query_one("#campaigns-table", DataTable)
        campaigns.zebra_stripes = False
        campaigns.add_columns("Game", "Campaign", "Status", "Linked", "Progress", "Allowed", "Drops")

        channels = self.query_one("#channels-table", DataTable)
        channels.zebra_stripes = False
        channels.cursor_type = "row"
        channels.add_columns("Channel", "Status", "Game", "Drops", "Viewers", "ACL")

        priority = self.query_one("#priority-table", DataTable)
        priority.cursor_type = "row"
        priority.add_columns("#", "Game")

        exclude = self.query_one("#exclude-table", DataTable)
        exclude.cursor_type = "row"
        exclude.add_columns("Game")

        streamers = self.query_one("#streamer-table", DataTable)
        streamers.cursor_type = "row"
        streamers.add_columns("#", "Channel")

        predictions = self.query_one("#predictions-table", DataTable)
        predictions.zebra_stripes = False
        predictions.add_columns(
            "Channel", "Status", "Timing", "Balance", "Bet / plan", "Pool", "Users", "Decision"
        )

    def _refresh_later(self, callback: abc.Callable[[], None]) -> None:
        if self.is_running and self._ready_for_refresh:
            self.call_next(callback)

    def _widget(self, selector: str, widget_type: type[_WidgetT]) -> _WidgetT | None:
        try:
            return self.query_one(selector, widget_type)
        except (NoMatches, ScreenStackError):
            return None

    def refresh_all(self) -> None:
        self.refresh_status()
        self.refresh_login()
        self.refresh_progress()
        self.refresh_channels()
        self.refresh_campaigns()
        self.refresh_predictions()
        self.refresh_settings(sync_inputs=True)
        self.refresh_logs()

    def refresh_status_later(self) -> None:
        self._refresh_later(self.refresh_status)

    def refresh_login_later(self) -> None:
        self._refresh_later(self.refresh_login)

    def refresh_progress_later(self) -> None:
        self._refresh_later(self.refresh_progress)

    def refresh_channels_later(self) -> None:
        self._refresh_later(self.refresh_channels)

    def refresh_campaigns_later(self) -> None:
        self._refresh_later(self.refresh_campaigns)

    def refresh_settings_later(self) -> None:
        self._refresh_later(lambda: self.refresh_settings(sync_inputs=True))

    def refresh_predictions_later(self) -> None:
        self._refresh_later(self.refresh_predictions)

    def append_log_later(self, line: str) -> None:
        if self.is_running and self._ready_for_refresh:
            self.call_next(lambda: self.append_log(line))

    def show_point_notice_later(self, message: str) -> None:
        if self.is_running and self._ready_for_refresh:
            self.call_next(lambda: self.notify(message, title="Channel points", timeout=3))

    def append_log(self, line: str) -> None:
        dashboard_log = self._widget("#dashboard-log", Log)
        full_log = self._widget("#full-log", Log)
        if dashboard_log is not None:
            dashboard_log.write_line(line)
        if full_log is not None:
            full_log.write_line(line)

    def refresh_logs(self) -> None:
        for line in self.state.logs[-100:]:
            self.append_log(line)

    def refresh_status(self) -> None:
        status = self._widget("#status-text", Static)
        if status is not None:
            status.update(f"{self.state.status}\nMode: {self.state.icon_state}")
        activity = self._widget("#activity-text", Static)
        if activity is not None:
            watching = next((channel for channel in self.state.channels.values() if channel.watching), None)
            priority = bool(watching and watching.name.lower() in {name.lower() for name in self.state.streamers})
            prediction = next((item for item in self.state.predictions if watching and str(item.get("channel", "")).lower() == watching.name.lower()), None)
            settings = self.state.prediction_settings
            betting = "OFF" if not settings.get("auto_bet") else "DRY RUN" if settings.get("dry_run", True) else "ARMED"
            points = prediction.get("balance") if prediction else None
            watching_text = f"Watching: @{watching.name}{' · priority' if priority else ''}" if watching else "Watching: idle"
            points_text = f"{points:,}" if points is not None else "—"
            activity.update(
                f"{watching_text}\nBets: {betting} · Points: {points_text}"
                f"\nCampaigns: {self.state.campaign_source}"
            )

    def refresh_login(self) -> None:
        login = self.state.login
        login_text = self._widget("#login-text", Static)
        login_url = self._widget("#login-url", Static)
        if login_text is not None:
            login_text.update(f"{login.status}\nUser: {login.user_id}")
        if login_url is not None:
            if login.activation_url:
                login_url.update(f"URL: {login.activation_url}\nCode: {login.user_code}")
            else:
                login_url.update("")
        actions = self._widget("#login-actions", Horizontal)
        if actions is not None:
            actions.display = bool(login.activation_url)

    def refresh_progress(self) -> None:
        drop = self.state.current_drop
        drop_title = self._widget("#drop-title", Static)
        drop_remaining = self._widget("#drop-remaining", Static)
        drop_bar = self._widget("#drop-bar", ProgressBar)
        campaign_title = self._widget("#campaign-title", Static)
        campaign_bar = self._widget("#campaign-bar", ProgressBar)
        if drop_title is not None:
            drop_title.update(f"{drop.game}\n{drop.rewards} ({drop.drop_percent})")
        if drop_remaining is not None:
            drop_remaining.update(f"Remaining: {drop.remaining}")
        if drop_bar is not None:
            drop_bar.update(progress=clamp_progress(drop.drop_progress) * 100)
        if campaign_title is not None:
            campaign_title.update(f"{drop.campaign} ({drop.campaign_percent})")
        if campaign_bar is not None:
            campaign_bar.update(progress=clamp_progress(drop.campaign_progress) * 100)

    def refresh_channels(self) -> None:
        table = self._widget("#channels-table", DataTable)
        if table is None:
            return
        table.clear()
        network = self._widget("#prediction-network", Static)
        if network is not None and self.state.predictions:
            first = self.state.predictions[0]
            location = first.get("request_location") or "unknown"
            ip = first.get("request_ip") or "IP unavailable"
            availability = str(first.get("betting_availability") or "UNKNOWN").lower()
            network.update(
                f"Twitch request location: {location} ({ip}) · "
                f"Betting availability: {availability}"
            )
        for channel in self.state.channels.values():
            label = f"> {channel.name}" if channel.watching else channel.name
            row = (label, *channel.row[1:])
            table.add_row(*row, key=channel.iid)

    def refresh_campaigns(self) -> None:
        table = self._widget("#campaigns-table", DataTable)
        if table is None:
            return
        table.clear()
        filters = self.state.campaign_filters
        for campaign in self.state.campaigns.values():
            if not self._campaign_visible(campaign):
                continue
            table.add_row(
                campaign.game,
                campaign.name,
                campaign.status,
                "yes" if campaign.linked else "no",
                campaign.percent,
                campaign.allowed_channels,
                "\n".join(campaign.drops),
                key=campaign.id,
            )
        self._syncing_settings = True
        try:
            self._set_checkbox("#filter-not-linked", filters.show_not_linked)
            self._set_checkbox("#filter-upcoming", filters.show_upcoming)
            self._set_checkbox("#filter-expired", filters.show_expired)
            self._set_checkbox("#filter-excluded", filters.show_excluded)
            self._set_checkbox("#filter-finished", filters.show_finished)
        finally:
            self._syncing_settings = False

    def refresh_predictions(self) -> None:
        table = self._widget("#predictions-table", DataTable)
        if table is None:
            return
        table.clear()
        settings = self.state.prediction_settings
        will_bet = bool(settings.get("auto_bet") and not settings.get("dry_run", True))
        for prediction in self.state.predictions:
            outcomes = prediction.get("outcomes", [])
            stake = int(prediction.get("stake") or prediction.get("suggested_stake") or 0)
            target = prediction.get("suggested_outcome_title", "")
            table.add_row(
                f"@{prediction.get('channel', '')}",
                prediction.get("status", "IDLE"),
                prediction_timing(prediction, will_bet=will_bet),
                str(prediction.get("balance") or "-"),
                f"{stake:,} · {target}" if stake else "-",
                str(sum(int(outcome.get("points", 0)) for outcome in outcomes)),
                str(sum(int(outcome.get("users", 0)) for outcome in outcomes)),
                prediction.get("last_error") or prediction.get("decision", ""),
                key=str(prediction.get("channel_id", prediction.get("channel", ""))),
            )

    def refresh_prediction_timers(self) -> None:
        table = self._widget("#predictions-table", DataTable)
        if table is None:
            return
        settings = self.state.prediction_settings
        will_bet = bool(settings.get("auto_bet") and not settings.get("dry_run", True))
        for prediction in self.state.predictions:
            try:
                table.update_cell(
                    str(prediction.get("channel_id", prediction.get("channel", ""))),
                    "Timing",
                    prediction_timing(prediction, will_bet=will_bet),
                )
            except CellDoesNotExist:
                continue

    def _campaign_visible(self, campaign: Any) -> bool:
        filters = self.state.campaign_filters
        if campaign.required_minutes <= 0:
            return False
        if not filters.show_not_linked and not campaign.linked:
            return False
        if campaign.upcoming and not filters.show_upcoming:
            return False
        if campaign.expired and not filters.show_expired:
            return False
        if campaign.excluded and not filters.show_excluded:
            return False
        if campaign.finished and not filters.show_finished:
            return False
        return campaign.active or campaign.upcoming or campaign.expired

    def refresh_settings(self, *, sync_inputs: bool = False) -> None:
        settings = self._widget("#settings-text", Static)
        if settings is not None:
            settings.update(self.state.settings_text)
        if sync_inputs:
            self._syncing_settings = True
            try:
                self._sync_settings_widgets()
            finally:
                self._syncing_settings = False

    def _sync_settings_widgets(self) -> None:
        mode = self._widget("#priority-mode-select", Select)
        if mode is not None:
            mode.set_options(self.PRIORITY_MODE_OPTIONS)
            mode.value = self.state.priority_mode

        farm_unlinked = self._widget("#farm-unlinked", Checkbox)
        if farm_unlinked is not None:
            farm_unlinked.value = self.state.farm_unlinked
            farm_unlinked.disabled = self.state.priority_mode != "Priority list only"

        badges_emotes = self._widget("#badges-emotes", Checkbox)
        if badges_emotes is not None:
            badges_emotes.value = self.state.enable_badges_emotes

        auto_farm_badges = self._widget("#auto-farm-badges", Checkbox)
        if auto_farm_badges is not None:
            auto_farm_badges.value = self.state.auto_farm_badges

        trust_allowed = self._widget("#trust-allowed-channels", Checkbox)
        skip_unfinishable = self._widget("#skip-unfinishable-drops", Checkbox)
        if skip_unfinishable is not None:
            skip_unfinishable.value = self.state.skip_unfinishable_drops
        if trust_allowed is not None:
            trust_allowed.value = self.state.trust_allowed_channels

        game_select = self._widget("#game-select", Select)
        if game_select is not None:
            options = [(game, game) for game in self.state.available_games]
            game_select.set_options(options)

        priority = self._widget("#priority-table", DataTable)
        if priority is not None:
            priority.clear()
            for idx, game in enumerate(self.state.priority, start=1):
                priority.add_row(str(idx), game, key=game)

        exclude = self._widget("#exclude-table", DataTable)
        if exclude is not None:
            exclude.clear()
            for game in self.state.exclude:
                exclude.add_row(game, key=game)

        streamers = self._widget("#streamer-table", DataTable)
        if streamers is not None:
            streamers.clear()
            for idx, login in enumerate(self.state.streamers, start=1):
                streamers.add_row(str(idx), f"@{login}", key=login)

        self._set_checkbox("#idle-streamer-watch", self.state.idle_streamer_watch)
        prediction_settings = self.state.prediction_settings
        self._set_checkbox("#prediction-auto-bet", bool(prediction_settings.get("auto_bet")))
        self._set_checkbox(
            "#prediction-always-underdog",
            bool(prediction_settings.get("always_bet_underdog")),
        )
        self._set_checkbox("#prediction-dry-run", bool(prediction_settings.get("dry_run", True)))
        risk = self._widget("#prediction-risk", Select)
        if risk is not None:
            risk.value = int(prediction_settings.get("risk_level", 0))
        fields = {
            "#prediction-min-stake": "min_stake", "#prediction-max-stake": "max_stake",
            "#prediction-reserve": "reserve", "#prediction-min-users": "min_users",
            "#prediction-min-pool": "min_pool", "#prediction-edge": "edge_percent",
            "#prediction-short-window": "short_window_seconds",
            "#prediction-short-lead": "short_lead_seconds",
            "#prediction-long-delay": "long_delay_seconds",
            "#prediction-long-lead": "long_lead_seconds",
        }
        for selector, key in fields.items():
            entry = self._widget(selector, Input)
            if entry is not None and key in prediction_settings:
                entry.value = str(prediction_settings[key])

    def _set_checkbox(self, selector: str, value: bool) -> None:
        checkbox = self._widget(selector, Checkbox)
        if checkbox is not None:
            if selector in self.PREDICTION_TOGGLE_LABELS:
                checkbox.label = f"{'ON' if value else 'OFF'} - {self.PREDICTION_TOGGLE_LABELS[selector]}"
            if checkbox.value != value:
                checkbox.value = value

    def selected_channel_id(self) -> str | None:
        table = self._widget("#channels-table", DataTable)
        if table is None:
            return None
        if table.row_count == 0 or table.cursor_row < 0:
            return None
        try:
            row_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
        except Exception:
            return None
        if row_key is None:
            return None
        return str(row_key.value)

    def action_request_quit(self) -> None:
        self.exit()
        self._on_close()

    def action_reload(self) -> None:
        self._on_reload()

    def action_invalidate_auth(self) -> None:
        self._on_invalidate_auth()

    def action_switch_channel(self) -> None:
        self._on_switch()

    def action_open_browser(self) -> None:
        self.open_activation_url()

    def action_copy_login_url(self) -> None:
        self.copy_activation_url()

    def action_add_priority(self) -> None:
        game = self._selected_game()
        if game:
            self._on_add_priority_game(game)

    def action_add_exclude(self) -> None:
        game = self._selected_game()
        if game:
            self._on_add_exclude_game(game)

    def open_activation_url(self) -> None:
        url = self.state.login.activation_url
        if url:
            webbrowser.open(url)
            self.notify("Opened login URL in browser")

    def copy_activation_url(self) -> None:
        url = self.state.login.activation_url
        if url:
            self.copy_to_clipboard(url)
            self.notify("Copied login URL")

    def on_button_pressed(self, event: Button.Pressed) -> None:
        button_id = event.button.id
        if button_id == "open-browser":
            self.open_activation_url()
        elif button_id == "copy-url":
            self.copy_activation_url()
        elif button_id == "reload":
            self._on_reload()
        elif button_id == "invalidate-auth":
            self._on_invalidate_auth()
        elif button_id == "add-priority":
            self.action_add_priority()
        elif button_id == "add-exclude":
            self.action_add_exclude()
        elif button_id == "remove-priority":
            game = self._selected_table_key("#priority-table")
            if game:
                self._on_remove_priority_game(game)
        elif button_id == "remove-exclude":
            game = self._selected_table_key("#exclude-table")
            if game:
                self._on_remove_exclude_game(game)
        elif button_id == "priority-up":
            game = self._selected_table_key("#priority-table")
            if game:
                self._on_move_priority_game(game, -1)
        elif button_id == "priority-down":
            game = self._selected_table_key("#priority-table")
            if game:
                self._on_move_priority_game(game, 1)
        elif button_id == "add-streamer":
            entry = self._widget("#streamer-input", Input)
            if entry is not None and entry.value.strip():
                self._on_add_streamer(entry.value)
                entry.value = ""
        elif button_id in {"streamer-up", "streamer-down", "remove-streamer"}:
            login = self._selected_table_key("#streamer-table")
            if login and button_id == "remove-streamer":
                self._on_remove_streamer(login)
            elif login:
                self._on_move_streamer(login, -1 if button_id == "streamer-up" else 1)
        elif button_id == "save-predictions":
            try:
                self._on_set_prediction_settings(self._prediction_settings())
            except ValueError as exc:
                self.notify(str(exc), severity="error")

    def on_input_submitted(self, event: Input.Submitted) -> None:
        if event.input.id == "streamer-input" and event.value.strip():
            self._on_add_streamer(event.value)
            event.input.value = ""

    def on_select_changed(self, event: Select.Changed) -> None:
        if self._syncing_settings:
            return
        if event.select.id == "priority-mode-select" and event.value != Select.NULL:
            mode_name = str(event.value)
            if mode_name != self.state.priority_mode:
                self._on_set_priority_mode(mode_name)

    def on_checkbox_changed(self, event: Checkbox.Changed) -> None:
        selector = f"#{event.checkbox.id}"
        if selector in self.PREDICTION_TOGGLE_LABELS:
            event.checkbox.label = (
                f"{'ON' if event.value else 'OFF'} - {self.PREDICTION_TOGGLE_LABELS[selector]}"
            )
        if self._syncing_settings:
            return
        checkbox_id = event.checkbox.id
        if checkbox_id == "farm-unlinked":
            if event.value != self.state.farm_unlinked:
                self._on_set_farm_unlinked(event.value)
            return
        if checkbox_id == "badges-emotes":
            if event.value != self.state.enable_badges_emotes:
                self._on_set_badges_emotes(event.value)
            return
        if checkbox_id == "auto-farm-badges":
            if event.value != self.state.auto_farm_badges:
                self._on_set_auto_farm_badges(event.value)
            return
        if checkbox_id == "trust-allowed-channels":
            if event.value != self.state.trust_allowed_channels:
                self._on_set_trust_allowed_channels(event.value)
            return
        if checkbox_id == "skip-unfinishable-drops":
            if event.value != self.state.skip_unfinishable_drops:
                self._on_set_skip_unfinishable_drops(event.value)
            return
        if checkbox_id == "idle-streamer-watch":
            if event.value != self.state.idle_streamer_watch:
                self._on_set_idle_streamer_watch(event.value)
            return
        filters = self.state.campaign_filters
        if checkbox_id == "filter-not-linked":
            filters.show_not_linked = event.value
        elif checkbox_id == "filter-upcoming":
            filters.show_upcoming = event.value
        elif checkbox_id == "filter-expired":
            filters.show_expired = event.value
        elif checkbox_id == "filter-excluded":
            filters.show_excluded = event.value
        elif checkbox_id == "filter-finished":
            filters.show_finished = event.value
        else:
            return
        self.refresh_campaigns()

    def _prediction_settings(self) -> dict[str, Any]:
        def value(selector: str, *, floating: bool = False) -> int | float:
            entry = self._widget(selector, Input)
            if entry is None:
                raise ValueError("Prediction settings are not ready.")
            try:
                return float(entry.value) if floating else int(entry.value)
            except ValueError as exc:
                raise ValueError(f"Invalid prediction value: {entry.value!r}.") from exc

        auto = self._widget("#prediction-auto-bet", Checkbox)
        always = self._widget("#prediction-always-underdog", Checkbox)
        dry = self._widget("#prediction-dry-run", Checkbox)
        risk = self._widget("#prediction-risk", Select)
        return {
            "auto_bet": bool(auto and auto.value),
            "always_bet_underdog": bool(always and always.value),
            "dry_run": bool(dry and dry.value),
            "risk_level": int(risk.value) if risk is not None and risk.value != Select.NULL else 0,
            "min_stake": value("#prediction-min-stake"),
            "max_stake": value("#prediction-max-stake"), "reserve": value("#prediction-reserve"),
            "min_users": value("#prediction-min-users"), "min_pool": value("#prediction-min-pool"),
            "edge_percent": value("#prediction-edge", floating=True),
            "short_window_seconds": value("#prediction-short-window"),
            "short_lead_seconds": value("#prediction-short-lead"),
            "long_delay_seconds": value("#prediction-long-delay"),
            "long_lead_seconds": value("#prediction-long-lead"),
        }

    def _selected_game(self) -> str | None:
        select = self._widget("#game-select", Select)
        if select is None or select.value == Select.NULL:
            return None
        return str(select.value)

    def _selected_table_key(self, selector: str) -> str | None:
        table = self._widget(selector, DataTable)
        if table is None or table.row_count == 0 or table.cursor_row < 0:
            return None
        try:
            row_key = table.coordinate_to_cell_key(table.cursor_coordinate).row_key
        except Exception:
            return None
        if row_key is None:
            return None
        return str(row_key.value)


asyncio_event_setter = abc.Callable[[], None]
