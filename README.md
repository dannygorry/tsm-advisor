# tsm-advisor

`tsm_ah.py` is the single entry point: its original commands (`status`, `flips`, `post`, `item`, `gaps`, `movers`) still work, every command first archives new TSM data, and the framework commands below also run through it (`python tsm_ah.py predict`).
The Claude skill lives in `skill/SKILL.md`; copy it to `C:\Users\Dannyg\.claude\skills\wow-ah-advisor\SKILL.md`.

Market history, trends, event-driven predictions and scoring for WoW Forever, built on the
data the TradeSkillMaster desktop app already downloads into `AppData.lua`.
Python 3.11+, standard library only, everything stays on your PC.

## Slice 1: history archive

TSM overwrites `AppData.lua` on every sync, so the archive copies each dataset into
`market.db` (SQLite) once per `downloadTime`.

```
python -m tsmadv archive          # store any new datasets (safe to run as often as you like)
python -m tsmadv archive-status   # what is stored and how fresh it is
python -m tsmadv history 13444    # daily history for one item (id or i:13444)
python -m tsmadv history 13444 --scans 48   # raw hourly scans for the last 48 h
```

Add `--json` to any command for machine-readable output.

### Where things live

| What | Default | Override |
| --- | --- | --- |
| AppData.lua (Windows) | `E:\World of Warcraft\World of Warcraft\_forever_\Interface\AddOns\TradeSkillMaster_AppHelper\AppData.lua` | `--appdata`, `TSM_APPDATA`, or `WOW_FOLDER` |
| AppData.lua (macOS) | `/Applications/World of Warcraft/_forever_/Interface/AddOns/TradeSkillMaster_AppHelper/AppData.lua` | same |
| History DB | `market.db` next to this README (git-ignored) | `--db` or `TSM_ADVISOR_DB` |

### Keep capturing when you are not looking

Run once in PowerShell from the repo folder:

```
powershell -ExecutionPolicy Bypass -File scripts\register_archive_task.ps1
```

This adds a scheduled task that runs `archive` every 30 minutes while you are logged on.

On macOS, run `sh scripts/register_archive_task_mac.sh` instead (a launchd job, same schedule).

### What is stored

| Table | Holds | Kept |
| --- | --- | --- |
| `snapshot` | one row per dataset sync, unique on (kind, realm, downloadTime) | forever |
| `realm_scan` | hourly min buyout, listings, market value | 90 days |
| `realm_daily` | daily median/low/high price and listings per item | forever |
| `realm_hist` | TSM realm historical | forever |
| `region_daily` | region market value, historical, sale avg, sold/day, sale % | forever |

Money is in copper; times are Unix seconds UTC. TSM's raw values are stored as-is.

## No PC needed: TSM public data

TradeSkillMaster publishes free price files for WoW Forever. `python -m tsmadv fetch-public`
downloads the Roleplay PvP Alliance realm file (about every 3 hours) and the US region file
(daily), only when they changed, and archives them like AppData.lua syncs. They have prices
but no listing counts, so supply crash/flood signals still need AppData.lua.

The **Market archive** GitHub Action does this every 3 hours, keeps `market.db` in the Actions
cache (readable only by this repo's workflows), and writes the current calls and scorecard to
each run's summary.

Pricing data from [TradeSkillMaster](https://tradeskillmaster.com). Per their
[terms](https://tradeskillmaster.com/public-data): credit them, don't republish the data in bulk,
download each file at most once per update.

## Commands at a glance

| Command | What it does |
| --- | --- |
| `archive`, `fetch-public`, `archive-status`, `history <item>` | store and read market history |
| `trends`, `report <item>`, `cycles <item>` | movers, signals and data-quality flags |
| `chars ...` | your characters, professions and on/off toggles (`characters.json`, git-ignored) |
| `items fetch/show/new/set` | item names and categories from the Blizzard API (cached 30 days) |
| `event add/list/remove/seed`, `outlook` | curated event calendar and the categories it moves (`rules.json`) |
| `predict`, `advise <item>` | buy / post / hold / skip calls with confidence and evidence, logged |
| `score`, `scorecard` | judge past calls against what prices really did |

First run on a new machine:

```
python -m tsmadv archive
python -m tsmadv event seed
python -m tsmadv chars add YourMain --prof Alchemy --prof Herbalism
python -m tsmadv items fetch        # after setting the Blizzard env vars
```

## Secrets (Blizzard API)

Later slices use the Blizzard Game Data API. Its client ID and secret are read **only**
from environment variables and are never written to disk by this code:

Windows (PowerShell, then open a new window):

```
setx BLIZZARD_CLIENT_ID "your-id"
setx BLIZZARD_CLIENT_SECRET "your-secret"
```

macOS (add to `~/.zshrc`, then open a new Terminal):

```
export BLIZZARD_CLIENT_ID="your-id"
export BLIZZARD_CLIENT_SECRET="your-secret"
```

Set them on the machine that runs this code, which is the one where TSM writes `AppData.lua`.

This repository is public: never commit keys, `.env` files or `market.db`.
`.gitignore` already excludes them.

## Tests

```
python -m unittest discover -s tests -t .
```

Tests use small synthetic `AppData.lua` fixtures in `tests/fixtures/`.
