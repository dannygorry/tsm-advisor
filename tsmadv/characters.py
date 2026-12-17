"""Your characters, their professions, and an on/off toggle for each.

Stored in characters.json beside the code (git-ignored; override with
$TSM_ADVISOR_CHARS). Predictions only look at professions of enabled
characters, so switching a character off removes its crafts and mats from
the suggestions without deleting it.
"""

from __future__ import annotations

import json
import os
from dataclasses import asdict, dataclass, field
from pathlib import Path

DEFAULT_PATH = Path(__file__).resolve().parent.parent / "characters.json"

PROFESSIONS = {
    # crafting
    "alchemy": "Alchemy", "blacksmithing": "Blacksmithing", "enchanting": "Enchanting",
    "engineering": "Engineering", "leatherworking": "Leatherworking", "tailoring": "Tailoring",
    "jewelcrafting": "Jewelcrafting", "inscription": "Inscription",
    # gathering
    "herbalism": "Herbalism", "mining": "Mining", "skinning": "Skinning",
    # secondary
    "cooking": "Cooking", "fishing": "Fishing", "first aid": "First Aid",
}
GATHERING = {"Herbalism", "Mining", "Skinning", "Fishing"}

DEFAULT_PROFILE = {
    "max_hold_days": 14,     # longest you are willing to sit on stock
    "gold_budget": None,     # gold you are happy to tie up in stock; None = not set
    "bank_slots": None,      # free bag/bank slots for stockpiles; None = not set
}


def normalize_profession(name: str) -> str:
    key = name.strip().lower().replace("_", " ")
    if key not in PROFESSIONS:
        raise ValueError(f"unknown profession {name!r}; known: {', '.join(sorted(PROFESSIONS.values()))}")
    return PROFESSIONS[key]


@dataclass
class Character:
    name: str
    realm: str = "Roleplay PvP"
    faction: str = "Alliance"
    professions: list[str] = field(default_factory=list)
    enabled: bool = True
    notes: str = ""


@dataclass
class Roster:
    characters: list[Character] = field(default_factory=list)
    profile: dict = field(default_factory=lambda: dict(DEFAULT_PROFILE))
    path: Path | None = None

    # -------- persistence
    @classmethod
    def load(cls, path: str | os.PathLike | None = None) -> "Roster":
        path = Path(path or os.environ.get("TSM_ADVISOR_CHARS") or DEFAULT_PATH)
        if not path.exists():
            return cls(path=path)
        data = json.loads(path.read_text(encoding="utf-8"))
        chars = [Character(**c) for c in data.get("characters", [])]
        profile = {**DEFAULT_PROFILE, **data.get("profile", {})}
        return cls(characters=chars, profile=profile, path=path)

    def save(self) -> None:
        assert self.path is not None
        data = {"characters": [asdict(c) for c in self.characters], "profile": self.profile}
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(data, indent=2) + "\n", encoding="utf-8")
        tmp.replace(self.path)

    # -------- edits
    def find(self, name: str) -> Character:
        for c in self.characters:
            if c.name.lower() == name.lower():
                return c
        raise KeyError(f"no character named {name!r}")

    def add(self, name: str, professions: list[str], realm: str | None = None,
            faction: str | None = None) -> Character:
        try:
            self.find(name)
        except KeyError:
            pass
        else:
            raise ValueError(f"{name} already exists")
        c = Character(name=name, professions=[normalize_profession(p) for p in professions])
        if realm:
            c.realm = realm
        if faction:
            c.faction = faction
        self.characters.append(c)
        return c

    def set_professions(self, name: str, professions: list[str]) -> Character:
        c = self.find(name)
        c.professions = [normalize_profession(p) for p in professions]
        return c

    def toggle(self, name: str, enabled: bool | None = None) -> Character:
        c = self.find(name)
        c.enabled = (not c.enabled) if enabled is None else enabled
        return c

    def remove(self, name: str) -> None:
        self.characters.remove(self.find(name))

    # -------- queries
    def active(self) -> list[Character]:
        return [c for c in self.characters if c.enabled]

    def active_professions(self) -> dict[str, list[str]]:
        """Profession -> enabled characters that have it."""
        out: dict[str, list[str]] = {}
        for c in self.active():
            for p in c.professions:
                out.setdefault(p, []).append(c.name)
        return out
