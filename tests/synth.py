"""Synthetic market history for tests: builds Dataset objects day by day."""

from tsmadv.appdata import Dataset

REALM = "Roleplay PvP-Alliance"
REGION = "Forever-US"
DAY0 = 1764547200  # 2025-12-01 00:00 UTC, a Monday


def scan(ts, items):
    """items: {item: (min_buyout, num_auctions[, market_value_recent])}"""
    return Dataset(tag="AUCTIONDB_NON_COMMODITY_DATA", realm=REALM, download_time=ts,
                   fields=["itemString", "minBuyout", "numAuctions", "marketValueRecent"],
                   rows=[{"itemString": k, "minBuyout": v[0], "numAuctions": v[1],
                          "marketValueRecent": v[2] if len(v) > 2 else v[0]}
                         for k, v in items.items()])


def region(ts, items):
    """items: {item: (region_market_value, sold_per_day, sale_pct)}"""
    return [
        Dataset(tag="AUCTIONDB_REGION_STAT", realm=REGION, download_time=ts,
                fields=["itemString", "regionMarketValue"],
                rows=[{"itemString": k, "regionMarketValue": v[0]} for k, v in items.items()]),
        Dataset(tag="AUCTIONDB_REGION_SALE", realm=REGION, download_time=ts + 60,
                fields=["itemString", "regionSale", "regionSoldPerDay", "regionSalePercent"],
                rows=[{"itemString": k, "regionSale": v[0], "regionSoldPerDay": v[1], "regionSalePercent": v[2]}
                      for k, v in items.items()]),
    ]


def build(conn, days, day_fn, scans_per_day=4, region_fn=None):
    """day_fn(day_index) -> {item: (price, listings)}; region_fn(day_index) -> {item: (...)}."""
    from tsmadv import store
    for d in range(days):
        datasets = []
        for s in range(scans_per_day):
            ts = DAY0 + d * 86400 + s * (86400 // scans_per_day)
            datasets.append(scan(ts, day_fn(d)))
        if region_fn:
            datasets.extend(region(DAY0 + d * 86400 + 3600, region_fn(d)))
        store.ingest(conn, datasets, now=DAY0 + (d + 1) * 86400)
    return DAY0 + days * 86400 - 3600  # "now": an hour before midnight on the last day
