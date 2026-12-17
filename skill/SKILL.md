---
name: wow-ah-advisor
description: Answer WoW Forever auction-house questions (what to flip, what to stock up on before new content, what to post and at what price, what is missing from the AH, what is spiking) from the user's TradeSkillMaster data and market history. Use for "scan the AH", "what should I flip", "what should I stock up on", "what should I post X at", "AH advice", "is X worth buying", any TSM or market question.
---

# WoW AH advisor

Repo: `E:\Dev Work\WoW\tsm-advisor` (Python 3.11, standard library only). Run from that folder in PowerShell:
`python tsm_ah.py <command>`. Add `--json` to read the output yourself.

Realm "Roleplay PvP" Alliance (TSM name `Roleplay PvP-Alliance`), region `Forever-US`.
Data: the TSM desktop app's `AppData.lua` (with listing counts), archived into `market.db` on every
command and by the "TSM Advisor archive" scheduled task every 30 minutes. TSM's free public files
(`fetch-public`) are the fallback when the PC data is stale; they have prices but no listing counts.

## First, every time
1. `python tsm_ah.py archive-status`. If the realm scan is over ~6 h old, tell the user to open the
   AH in game (TSM scans it) and let the TSM app sync, or run `python tsm_ah.py fetch-public`.
2. Then answer with the commands below.

## Commands
| Question | Command |
| --- | --- |
| What should I flip / stock up on / post? | `predict` (`--mine` = only my professions, `--category flask`) |
| Should I buy / post / hold X? | `advise <itemId>` |
| Everything about X | `report <itemId>`, `history <itemId>`, `cycles <itemId>`, `item <itemId>` |
| What price should I post X at? | `post <itemId>` |
| What is moving? | `trends`, `movers` |
| Sells well region-wide, missing here | `gaps` |
| What will upcoming content move? | `outlook`, `event list` |
| How good have past calls been? | `scorecard` |

Legacy quick scans still work: `status`, `flips`, `post`, `item`, `gaps`, `movers`
(`--no-names` skips Wowhead name lookups).

## How to advise
- Do not relay tables. Judge them: say buy, post, hold or skip, with the numbers: buy-under price,
  relist price, horizon, gain after the 5% AH cut (15% at the neutral house), sold/day and sale rate.
- Use only the last 14 days (the user's rule). Baselines are TSM's 14-day realm market value and
  region market value. TSM `historical` (60-day) and region sale average (no stated window) are
  reference only.
- Quick flips need liquidity: region sold/day of at least 2, a sale rate of at least 20%, and more
  than 10% margin after the cut. If TSM's recent value is about the lowest price, the whole realm has
  dropped, so relist near realm market value, not the old highs.
- Weigh profit by sold/day and sale rate: 10g that sells 20 times a day beats 100g once a week.
- Always repeat the data-quality flags: **thin**, **suspicious**, **stale**, **young history**,
  **no listing counts**. One listing, a price far above region value, or a sale rate under ~10% means
  the "value" may be fake.
- Give each call's confidence and probability and its evidence lines, including ones marked "(against)".
  `predict` and `advise` log every call before showing it; never invent a call the tool did not make.
- Gold only. Never give advice on real-money trades.
- When showing TSM public-file prices, credit "Pricing data from TradeSkillMaster".

## Keeping it current
- New content announced: `event add --date YYYY-MM-DD --kind new_raid --title "..." --source <url>`
  (`--certainty estimated`, extra `--tag new_dungeon`). Kinds: new_raid, new_dungeon, new_phase,
  new_zone, profession_change, pvp_season, launch, holiday. Read Blizzard news or other pages only when
  the user asks. Never automate fetching warcraft.wiki.gg (robots.txt and wiki.gg terms forbid it) or wow.gg.
- Characters: `chars`, `chars add Name --prof Alchemy --prof Herbalism`, `chars off Name`, `chars on Name`,
  `chars profile --set max_hold_days=14 --set gold_budget=5000`.
- Item categories: `items fetch` (Blizzard API; keys in the BLIZZARD_CLIENT_ID / BLIZZARD_CLIENT_SECRET
  environment variables: never print or ask for them), `items new` for items first seen recently,
  `items set <itemId> --category flask` for anything the API does not know.
- If `scorecard` prints a WARNING, lower that rule's `weight` in `rules.json` and tell the user.
- The GitHub "Market archive" Action also archives TSM's public files every 3 hours and posts calls in
  its run summary: https://github.com/dannygorry/tsm-advisor/actions/workflows/market-archive.yml
