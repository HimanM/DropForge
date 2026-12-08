__version__ = "20.8.0.Opinionated_By_HimanM"
__prerelease__ = False
__release_message__ = """**DropForge 20.8 - Mobile Login, Predictions, and Terminal UI**

- Adds browser-free Twitch mobile login to the Web UI: authenticate on any phone or computer, then paste the final Twitch redirect address. No Chromium process or Twitch password is required on the server.
- Prefers Twitch's internal campaign catalogue for Android/mobile sessions, retains the public catalogue as a Web UI fallback, and displays the active discovery source in Web, TUI, and CLI dashboards.
- Adds prediction monitoring to the Web UI, Windows GUI, Textual TUI, and portable CLI for every configured priority streamer.
- Adds optional automatic prediction placement with conservative, balanced, and adventurous risk levels, configurable stake limits, balance reserve, pool/liquidity requirements, and separate short- and long-window timing.
- Keeps automatic betting off and dry-run mode on by default. Dry run shows the selected outcome, calculated stake, conservative edge, and scheduled decision time without spending Channel Points.
- Supports predictions with two or more outcomes and keeps submitted stakes, wins, losses, cancellations, and automatic refunds visible after submissions close.
- Uses the existing Twitch session and integrity proof, with bounded retries and a 15-minute circuit breaker instead of replacing credentials or repeatedly submitting.
- Claims available Channel Point bonus popups while watching and displays the current balance and point gains in the dashboard.
- Adds independent switches for idle priority-streamer watching and automatic betting. Drop and free-badge farming remain higher priority and are not displaced by idle viewing.
- Adds configurable long-prediction remaining-time placement, clears stale submission errors when Twitch later confirms a bet, and prevents duplicate placement after reconnects.
- Refreshes the Textual TUI for small and large terminals, exposes every prediction control, and keeps the prediction save action visible at all times.
- Compacts Web UI logs while preserving colored event categories and adds dashboard status for priority viewing, betting, Channel Points, and campaign discovery.

Automatic predictions can spend and lose Channel Points. Twitch terms must be accepted on the account, and point-based predictions remain unavailable in restricted regions such as Singapore. Keep dry run enabled until the displayed decisions match your risk tolerance. Twitch API or integrity changes may temporarily disable prediction placement without stopping normal drop farming."""
