"""Parse the TSM desktop app's AppData.lua.

The file holds one line per dataset, for example::

    select(2, ...).LoadData("AUCTIONDB_NON_COMMODITY_DATA","Roleplay PvP-Alliance",
        [[return {downloadTime=1734300000,fields={"itemString","minBuyout",...},
        data={{"i:2589",123,4,130},...}}]]) --<...>

Each dataset carries its own ``downloadTime``, so callers dedupe per dataset,
not per file. Values are kept exactly as TSM wrote them (copper as integers).
"""

from __future__ import annotations

import os
import re
import sys
from dataclasses import dataclass, field
from pathlib import Path

# Where the TSM desktop app writes the file, relative to the WoW flavour folder.
APPDATA_RELATIVE = Path("Interface") / "AddOns" / "TradeSkillMaster_AppHelper" / "AppData.lua"
WINDOWS_WOW_FOLDER = Path(r"E:\World of Warcraft\World of Warcraft\_forever_")
MAC_WOW_FOLDER = Path("/Applications/World of Warcraft/_forever_")


def default_wow_folder() -> Path:
    return MAC_WOW_FOLDER if sys.platform == "darwin" else WINDOWS_WOW_FOLDER

_LOAD_RE = re.compile(
    r'LoadData\(\s*"(?P<tag>[^"]*)"\s*,\s*"(?P<realm>[^"]*)"\s*,\s*\[(?P<eq>=*)\[(?P<body>.*?)\](?P=eq)\]\s*\)',
    re.DOTALL,
)
_TOKEN_RE = re.compile(
    r"""
      (?P<ws>\s+|--[^\n]*)
    | (?P<str>"(?:[^"\\]|\\.)*"|'(?:[^'\\]|\\.)*')
    | (?P<bare>-?[0-9A-Za-z_]+(?:\.[0-9]+)?)
    | (?P<punct>[{}\[\]=,;])
    """,
    re.VERBOSE,
)


class Bare(str):
    """An unquoted token as written. TSM writes data values as bare base-32 numbers (e.g. 3I88)."""


# AppData stores these as integers in fixed units; divide to get real units.
# regionSoldPerDay: thousandths of an item a day. regionSalePercent: 1000 = 100%, stored here as a percent.
RAW_SCALE = {"regionSoldPerDay": 1000, "regionSalePercent": 10}


def decode_value(field: str, value):
    """Turn a raw AppData value into a number. Bare tokens are base 32, except itemString (decimal)."""
    if not isinstance(value, Bare):
        return value
    if field == "itemString":
        return normalize_item(value)
    try:
        if "." in value:
            number = float(value)
        else:
            number = int(value, 32)
    except ValueError:
        return str(value)
    scale = RAW_SCALE.get(field)
    return number / scale if scale else number


class AppDataError(ValueError):
    """AppData.lua could not be read or parsed."""


@dataclass
class Dataset:
    """One LoadData block: a dataset for one realm or region at one time."""

    tag: str  # e.g. AUCTIONDB_NON_COMMODITY_DATA
    realm: str  # e.g. "Roleplay PvP-Alliance" or "Forever-US"
    download_time: int | None
    fields: list[str] = field(default_factory=list)
    rows: list[dict] = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    @property
    def kind(self) -> str:
        """Tag without the AUCTIONDB_ prefix, e.g. NON_COMMODITY_DATA."""
        return self.tag.removeprefix("AUCTIONDB_")


def find_appdata(explicit: str | os.PathLike | None = None) -> Path:
    """Locate AppData.lua: argument, then $TSM_APPDATA, then $WOW_FOLDER, then the default."""
    if explicit:
        return Path(explicit)
    if os.environ.get("TSM_APPDATA"):
        return Path(os.environ["TSM_APPDATA"])
    folder = Path(os.environ.get("WOW_FOLDER") or default_wow_folder())
    return folder / APPDATA_RELATIVE


def normalize_item(value) -> str:
    """Give every item one spelling: 2589, "2589" and "i:2589" all become "i:2589"."""
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    text = str(value).strip()
    if text.isdigit():
        return f"i:{text}"
    return text


def parse_text(text: str) -> list[Dataset]:
    """Parse the whole file's text into auction datasets."""
    datasets = []
    for match in _LOAD_RE.finditer(text):
        body = match.group("body").strip()
        if not body.startswith("return"):
            continue
        try:
            table = _LuaReader(body[len("return"):]).read_value()
        except AppDataError as exc:
            raise AppDataError(f"{match.group('tag')} / {match.group('realm')}: {exc}") from exc
        # Only auction datasets have fields/data; APP_INFO and similar blocks are skipped.
        if not isinstance(table, dict) or "fields" not in table:
            continue
        datasets.append(_to_dataset(match.group("tag"), match.group("realm"), table))
    return datasets


def parse_file(path: str | os.PathLike) -> list[Dataset]:
    path = Path(path)
    try:
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        raise AppDataError(f"cannot read {path}: {exc}") from exc
    return parse_text(text)


def _to_dataset(tag: str, realm: str, table: dict) -> Dataset:
    fields = _as_list(table.get("fields"))
    raw_rows = _as_list(table.get("data"))
    rows = []
    if fields:
        for raw in raw_rows:
            values = _as_list(raw)
            if not values:
                continue
            row = {f: decode_value(f, v) for f, v in zip(fields, values)}
            if "itemString" in row:
                row["itemString"] = normalize_item(row["itemString"])
            rows.append(row)
    download_time = table.get("downloadTime")
    if isinstance(download_time, Bare):
        download_time = int(download_time) if download_time.isdigit() else None
    extra = {k: (str(v) if isinstance(v, Bare) else v) for k, v in table.items()
             if k not in ("fields", "data", "downloadTime")}
    return Dataset(
        tag=tag,
        realm=realm,
        download_time=int(download_time) if isinstance(download_time, (int, float)) else None,
        fields=[str(f) for f in fields],
        rows=rows,
        extra=extra,
    )


def _as_list(value) -> list:
    """Lua arrays come back as dicts keyed 1..n when they have holes; flatten them."""
    if value is None:
        return []
    if isinstance(value, list):
        return value
    if isinstance(value, dict):
        keys = sorted(k for k in value if isinstance(k, int))
        return [value[k] for k in keys]
    return [value]


class _LuaReader:
    """Reads the subset of Lua table syntax TSM writes: tables, strings, numbers, booleans, nil."""

    def __init__(self, text: str):
        self.tokens = []
        pos = 0
        for m in _TOKEN_RE.finditer(text):
            if m.start() != pos:
                raise AppDataError(f"unexpected text at {pos}: {text[pos:pos + 20]!r}")
            pos = m.end()
            kind = m.lastgroup
            if kind != "ws":
                self.tokens.append((kind, m.group()))
        if pos != len(text):
            raise AppDataError(f"unexpected text at {pos}: {text[pos:pos + 20]!r}")
        self.i = 0

    def _next(self):
        if self.i >= len(self.tokens):
            raise AppDataError("unexpected end of table")
        tok = self.tokens[self.i]
        self.i += 1
        return tok

    def _peek(self, offset: int = 0):
        j = self.i + offset
        return self.tokens[j] if j < len(self.tokens) else (None, None)

    def read_value(self):
        kind, text = self._next()
        if kind == "punct" and text == "{":
            return self._read_table()
        if kind == "str":
            return _unquote(text)
        if kind == "bare":
            return {"true": True, "false": False, "nil": None}.get(text, Bare(text))
        raise AppDataError(f"unexpected token {text!r}")

    def _read_table(self):
        array: list = []
        mapping: dict = {}
        while True:
            kind, text = self._peek()
            if kind is None:
                raise AppDataError("unclosed table")
            if kind == "punct" and text == "}":
                self.i += 1
                break
            if kind == "bare" and self._peek(1) == ("punct", "="):
                self.i += 2
                mapping[text] = self.read_value()
            elif kind == "punct" and text == "[":
                self.i += 1
                key = self.read_value()
                if isinstance(key, Bare):
                    key = int(key) if key.lstrip("-").isdigit() else str(key)
                if self._next() != ("punct", "]") or self._next() != ("punct", "="):
                    raise AppDataError("bad [key]= entry")
                mapping[key] = self.read_value()
            else:
                array.append(self.read_value())
            kind, text = self._peek()
            if kind == "punct" and text in (",", ";"):
                self.i += 1
        if not mapping:
            return array
        for n, value in enumerate(array, start=1):
            mapping[n] = value
        return mapping


_ESCAPES = {"n": "\n", "t": "\t", "r": "\r", "\\": "\\", '"': '"', "'": "'", "\n": "\n"}


def _unquote(text: str) -> str:
    body = text[1:-1]
    if "\\" not in body:
        return body
    out = []
    i = 0
    while i < len(body):
        ch = body[i]
        if ch == "\\" and i + 1 < len(body):
            nxt = body[i + 1]
            if nxt.isdigit():
                j = i + 1
                while j < len(body) and j < i + 4 and body[j].isdigit():
                    j += 1
                out.append(chr(int(body[i + 1:j])))
                i = j
                continue
            out.append(_ESCAPES.get(nxt, nxt))
            i += 2
            continue
        out.append(ch)
        i += 1
    return "".join(out)
