---
name: wow-ah-advisor
description: Answer WoW auction-house questions (what to flip, what to post and at what price, what is missing from the AH, what is spiking) from the user's local TradeSkillMaster data for WoW Forever. Use for "scan the AH", "what should I flip", "what should I post X at", "AH advice", "is X worth buying", any TSM or market question.
---

# WoW AH advisor

Script: `E:\Dev Work\WoW\tsm-advisor\tsm_ah.py` (Python 3.11). Run with PowerShell:
`python "E:\Dev Work\WoW\tsm-advisor\tsm_ah.py" <command>`

Data comes from the TSM desktop app's `AppData.lua` for `_forever_` (realm "Roleplay PvP", Alliance; region data "Forever-US"). Never scrape wow.gg: its terms forbid it.

## Commands
- `status`: age of each dataset. Run first. If realm scan data is over ~6h old, tell the user to open the AH in game (TSM scans it) and let the TSM app sync.
- `flips [--max-pct 70] [--min-sold 1] [--min-profit 1g]`: listings under X% of realm value, after the 5% cut.
- `post <id|name> ...`: posting price, floor, reason.
- `item <id|name> ...`: every stat for an item.
- `gaps [--min-sold 2] [--max-auctions 2]`: sells well region-wide, few or none listed here.
- `movers`: realm price now vs its own history.
- `--json` for raw output; `--no-names` to skip Wowhead name lookups. Name search only matches cached names; use item IDs otherwise.

## How to advise
- Do not relay tables. Judge them: say buy, post, hold, or skip, with the reason in numbers.
- Distrust thin data: one listing, `worth` far above region value, or sale% under ~10% means the "value" may be fake. Cross-check `item` (realm vs region value) before calling something a flip.
- Weigh profit by sold/day and sale%: a 100g profit that sells once a week loses to 10g that sells 20 times a day.
- Neutral house (Blackwater) cuts 15%, not 5%.
- Give gold amounts, never advice on real-money trades.
