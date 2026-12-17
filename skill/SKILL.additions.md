<!-- Append this section to C:\Users\Dannyg\.claude\skills\wow-ah-advisor\SKILL.md.
     The full skill rewrite comes in the last slice. -->

## Market history archive

Run from the tsm-advisor repo folder (on Windows `E:\Dev Work\WoW\tsm-advisor`).

- Before answering any market question, run `python -m tsmadv archive --quiet` so the latest
  TSM sync is stored. It only adds datasets whose downloadTime is new.
- `python -m tsmadv archive-status --json`: which datasets are stored, how many syncs, last sync
  age in hours. Flag the answer as **stale** if the realm scan is over 6 h old or region data
  over 36 h old.
- `python -m tsmadv history <item id> --json [--days 30]`: daily median, low and high price,
  median listings, scans, TSM realm historical, region market value, sold/day and sale %.
- `python -m tsmadv history <item id> --scans 48 --json`: raw hourly scans.
- History starts the day archiving started. With fewer than 7 days of scans, say the history
  is young and fall back to TSM's `historical` / `regionHistorical` values.
- Prices are copper. Never print or ask for the Blizzard client secret; it lives only in the
  `BLIZZARD_CLIENT_ID` / `BLIZZARD_CLIENT_SECRET` environment variables.
