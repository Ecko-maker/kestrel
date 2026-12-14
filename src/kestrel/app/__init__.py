"""The one app: `kestrel` with no arguments opens the console with a Settings panel (docs/one-app-design.md).

    settings.py   .kestrel/settings.json: switch positions only, never secrets; unknown values refused
    guard.py      Groq paused while a measurement queue's or bench run's lock names a live process
    profile.py    one settings snapshot: model, a fresh tool registry, its servers, its fingerprint
    runtime.py    the current profile, Apply (refused while a turn runs), Telegram and wake switches
    telegram.py   the Telegram bot inside the web server's event loop

The existing commands (`kestrel web`, `kestrel telegram`, terminal chat) never read the settings file: they keep
reading `.env` and flags exactly as before. The default app is the measured agent: no opt-in tools and no MCP
servers, so its fingerprint is the bench's default (tests/test_one_app.py).
"""
