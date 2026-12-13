import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch


@unittest.skipUnless(sys.platform == "win32", "Windows Tk settings smoke test")
class GUISettingsTests(unittest.TestCase):
    def test_deadline_checkbox_updates_only_the_isolated_settings(self):
        import tkinter as tk
        from tkinter import ttk
        from argparse import Namespace
        from core.settings import Settings
        from gui.components import SettingsPanel

        with tempfile.TemporaryDirectory() as directory, patch("core.settings.SETTINGS_PATH", Path(directory, "settings.json")):
            settings = Settings(Namespace())
            manager = SimpleNamespace(_twitch=SimpleNamespace(settings=settings, state_change=lambda _: lambda: None))
            root = tk.Tk()
            root.withdraw()
            try:
                with patch.object(SettingsPanel, "update_autostart"):
                    panel = SettingsPanel(manager, ttk.Frame(root))
                self.assertFalse(panel._vars["skip_unfinishable_drops"].get())
                def widgets(parent):
                    for child in parent.winfo_children():
                        yield child
                        yield from widgets(child)
                control = next(widget for widget in widgets(root)
                    if isinstance(widget, ttk.Checkbutton) and str(widget.cget("variable")) == str(panel._vars["skip_unfinishable_drops"]))
                control.invoke()
                self.assertTrue(settings.skip_unfinishable_drops)
                settings.save()
                self.assertTrue(Settings(Namespace()).skip_unfinishable_drops)
            finally:
                root.destroy()

    def test_open_reward_channel_shows_as_reward_enabled(self):
        import tkinter as tk
        from tkinter import ttk
        from gui.components import ChannelList

        root = tk.Tk()
        root.withdraw()
        try:
            twitch = SimpleNamespace(
                can_watch=lambda channel: True,
                state_change=lambda _: lambda: None,
            )
            manager = SimpleNamespace(_twitch=twitch, _style=ttk.Style(root))
            channels = ChannelList(manager, ttk.Frame(root))
            channel = SimpleNamespace(
                iid="open-reward",
                name="Badge channel",
                online=True,
                pending_online=False,
                game="Badge game",
                drops_enabled=False,
                viewers=42,
                acl_based=False,
            )

            channels.display(channel, add=True)

            self.assertEqual(channels._table.set(channel.iid, "drops"), "✔")
        finally:
            root.destroy()

    def test_inventory_free_badges_filter_hides_other_campaigns(self):
        import tkinter as tk
        from tkinter import ttk
        from core.settings import PriorityMode
        from gui.components import InventoryOverview

        class Campaign:
            required_minutes = 30
            eligible = True
            active = True
            upcoming = False
            expired = False
            finished = False
            has_free_badge = False
            game = SimpleNamespace(name="Example")

        class Frame:
            visible = None

            def grid(self):
                self.visible = True

            def grid_remove(self):
                self.visible = False

        root = tk.Tk()
        root.withdraw()
        try:
            settings = SimpleNamespace(
                priority_mode=PriorityMode.ENDING_SOONEST,
                exclude=set(),
                priority=[],
            )
            manager = SimpleNamespace(
                _twitch=SimpleNamespace(settings=settings),
                _cache=None,
                tabs=SimpleNamespace(add_view_event=lambda _: None),
            )
            inventory = InventoryOverview(manager, ttk.Frame(root))
            campaign = Campaign()
            frame = Frame()
            inventory._campaigns[campaign] = {"frame": frame, "status": None}
            inventory._filters["free_badges"].set(1)

            inventory._update_visibility(campaign)
            self.assertFalse(frame.visible)

            campaign.has_free_badge = True
            inventory._update_visibility(campaign)
            self.assertTrue(frame.visible)
        finally:
            root.destroy()
