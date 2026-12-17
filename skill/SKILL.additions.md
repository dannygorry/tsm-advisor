<!-- Append this section to C:\Users\Dannyg\.claude\skills\wow-ah-advisor\SKILL.md.
     A full rewrite that merges it with the tsm_ah.py commands comes once tsm_ah.py is in the repo. -->

## Market framework (tsmadv)

Run from the tsm-advisor repo folder (`E:\Dev Work\WoW\tsm-advisor`). Add `--json` to read output.

**Before any market answer** run `python -m tsmadv archive --quiet`. It stores new TSM datasets
(deduped on downloadTime) and scores past calls that are due.

| Question | Command |
| --- | --- |
| What should I flip / stock up on / post? | `predict` (`--mine` for my professions only, `--category flask`) |
| Should I buy/post/hold X? | `advise <item id>` |
| What is moving? | `trends` |
| Everything about X | `report <item id>`, `history <item id>`, `cycles <item id>` |
| What will upcoming content move? | `outlook`, `event list` |
| How good have the calls been? | `scorecard` |

Answer style:
- Give the action (buy / post / hold / skip), the numbers (buy-under price, sell target, horizon,
  return after the 5% AH cut), the confidence and its probability, and the evidence lines.
  Mention evidence marked "(against)".
- Always repeat data-quality flags: **thin**, **suspicious**, **stale**, **young history**.
  With young history, say trends are not available yet and the call leans on TSM's historical values.
- Calls from `predict` and `advise` are logged before they are shown; never invent a call that
  the tool did not make. Gold only, never real-money advice.

Keeping it current:
- New content announced? Add it: `event add --date YYYY-MM-DD --kind new_raid --title "..." --source <url>
  [--certainty estimated] [--tag new_dungeon]`. Read Blizzard's news or other pages only when the
  user asks, and never automate fetching warcraft.wiki.gg (robots.txt and wiki.gg terms forbid it) or wow.gg.
- Characters: `chars`, `chars add Name --prof Alchemy --prof Herbalism`, `chars off Name`, `chars on Name`,
  `chars profile --set max_hold_days=14 --set gold_budget=5000`.
- Item names/categories: `items fetch` (needs BLIZZARD_CLIENT_ID / BLIZZARD_CLIENT_SECRET env vars;
  never print or ask for them), `items new` for items first seen recently, `items set <item> --category flask`
  for anything the API does not know.
- If `scorecard` prints a WARNING, lower the matching rule's `weight` in `rules.json` and tell the user.
