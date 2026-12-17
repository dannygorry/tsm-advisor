"""Check the Blizzard credentials and find which API namespace knows WoW Forever items.

Prints only HTTP status codes and item names, never the credentials or token.
Run locally (env vars set) or from the 'Blizzard API probe' GitHub Action.
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from tsmadv.blizzard import BlizzardClient, BlizzardError, MissingCredentials  # noqa: E402

# Long-standing vanilla items: Peacebloom, Flask of the Titans, Major Healing Potion, Arcane Crystal
PROBE_ITEMS = [2447, 13510, 13446, 12363]
NAMESPACES = ["static-classic1x-us", "static-classic-us", "static-us",
              "static-forever-us", "static-classicforever-us"]


def main() -> int:
    try:
        client = BlizzardClient.from_env()
    except MissingCredentials as exc:
        print(f"FAIL: {exc}")
        return 2
    try:
        client._get_token()
    except BlizzardError as exc:
        print(f"FAIL: {exc}")
        return 1
    print("Token: OK")
    for ns in NAMESPACES:
        results = []
        for item in PROBE_ITEMS:
            status, data = client.get(f"/data/wow/item/{item}", ns)
            results.append(f"{item}={status}" + (f" ({data.get('name')})" if data else ""))
        print(f"{ns}: " + ", ".join(results))
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
