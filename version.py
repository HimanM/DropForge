__version__ = "20.8.1.Opinionated_By_HimanM"
__prerelease__ = False
__release_message__ = """**DropForge 20.8.1 - Badge Failover and Prediction Controls**

- Refreshes campaign and channel eligibility when a free-badge stream goes offline or stops being farmable, so the miner can move to another badge without a manual reload. Normal drops still regain priority first.
- Fixes invisible prediction checkbox labels in the Windows GUI and improves the prediction layout across desktop, Web, TUI, and CLI views.
- Adds an optional underdog fallback. When the conservative edge target is missed, it selects the most defensible underdog with a small risk-sized stake while retaining liquidity, reserve, minimum, maximum, and Twitch safety gates. It remains off by default.
- Displays the Twitch request IP, approximate location, and expected prediction availability in the Web UI, Windows GUI, TUI, and CLI. Twitch's own response remains authoritative.

Automatic predictions can spend and lose Channel Points. Keep dry run enabled until the displayed decisions match your risk tolerance. Twitch terms and regional availability can change independently of DropForge."""
