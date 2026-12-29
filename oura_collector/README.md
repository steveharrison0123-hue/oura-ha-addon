# Oura Collector

Reads an Oura Ring Gen 3 locally with [open_oura](https://github.com/Th0rgal/open_oura) and publishes each night to Home Assistant through MQTT. Experimental.

| Mode | What it does | Touches the ring? |
|---|---|---|
| `history` (default) | Publishes nights from `/share/oura/history.jsonl` | No |
| `pair` | Bonds with a **freshly reset** ring, installs a new key, turns on measurements, then stops | Yes |
| `collect` | Syncs every `sync_minutes` when the ring is nearby, and when **Sync now** is pressed | Yes |

It never resets a ring: that command is not in its list of permitted commands.

- The ring key and databases are in the add-on's private storage, which Home Assistant backups include. Uninstalling the add-on can delete them, so make a backup first.
- A 14-day summary for AI tools is written to `/share/oura/ai_summary.md` and `.json`.
- Not included yet: scores, steps and daytime heart rate.
