"""List active Polymarket markets + their token_ids.

Queries the Polymarket CLOB REST API and prints each market with the
two outcomes (YES/NO), each outcome's `token_id`, current price,
24h volume (if exposed), and end date. Copy the token_ids you want
into `config.yaml` under `platforms.polymarket.markets[].id`.

Usage:
    python scripts/list_polymarket_markets.py                   # all active
    python scripts/list_polymarket_markets.py bitcoin           # keyword filter
    python scripts/list_polymarket_markets.py --limit 200       # paging
    python scripts/list_polymarket_markets.py --sort volume     # rank by liquidity

Examples of what to copy into config.yaml:
    platforms:
      polymarket:
        markets:
          - id: "71321045679252212594626..."   # <- the YES token_id
            category: "btc_weekly"
            description: "Will BTC be above X this Friday?"
"""
from __future__ import annotations

import argparse
import asyncio
import sys
from datetime import datetime, timezone
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))

import httpx


CLOB_BASE = "https://clob.polymarket.com"
GAMMA_BASE = "https://gamma-api.polymarket.com"


BOLD = "\x1b[1m"
DIM = "\x1b[2m"
CYAN = "\x1b[36m"
GREEN = "\x1b[32m"
YELLOW = "\x1b[33m"
RESET = "\x1b[0m"


async def fetch_markets(limit: int = 100) -> list[dict]:
    """Fetch currently-tradeable markets from Gamma first, fallback to CLOB.

    Gamma API is what the polymarket.com UI uses — it exposes live volume
    and a `closed=false` filter that actually filters. The CLOB /markets
    endpoint we tried first returns legacy markets mixed in with live ones.
    """
    gamma = await _fetch_gamma(limit)
    if gamma:
        return gamma
    return await _fetch_clob(limit)


async def _fetch_gamma(limit: int) -> list[dict]:
    """GET gamma-api.polymarket.com/markets — highest signal endpoint."""
    async with httpx.AsyncClient(timeout=15) as client:
        try:
            r = await client.get(
                f"{GAMMA_BASE}/markets",
                params={
                    "closed": "false",
                    "active": "true",
                    "limit": min(limit, 500),
                    "order": "volume24hr",
                    "ascending": "false",
                },
            )
        except Exception as exc:
            print(f"gamma fetch failed: {exc}", file=sys.stderr)
            return []
        if r.status_code != 200:
            print(f"gamma non-200: {r.status_code} {r.text[:200]}", file=sys.stderr)
            return []
        data = r.json()
        if isinstance(data, dict):
            data = data.get("data") or []

    now = datetime.now(timezone.utc)
    out: list[dict] = []
    for m in data:
        # Only markets still trading — end_date_iso in the future.
        end_iso = m.get("endDate") or m.get("end_date_iso")
        if end_iso:
            try:
                end = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
                if end < now:
                    continue
            except (ValueError, AttributeError):
                pass
        out.append(_normalize_gamma(m))
    return out


def _normalize_gamma(m: dict) -> dict:
    """Map Gamma's shape to our shared CLOB-ish shape."""
    # Gamma tokens come as string-encoded JSON arrays inside `clobTokenIds`.
    import json as _json
    token_ids_raw = m.get("clobTokenIds") or "[]"
    outcomes_raw = m.get("outcomes") or "[]"
    prices_raw = m.get("outcomePrices") or "[]"
    try:
        token_ids = _json.loads(token_ids_raw) if isinstance(token_ids_raw, str) else token_ids_raw
    except Exception:
        token_ids = []
    try:
        outcomes = _json.loads(outcomes_raw) if isinstance(outcomes_raw, str) else outcomes_raw
    except Exception:
        outcomes = []
    try:
        prices = _json.loads(prices_raw) if isinstance(prices_raw, str) else prices_raw
    except Exception:
        prices = []

    tokens = []
    for i, tid in enumerate(token_ids):
        tokens.append({
            "outcome": outcomes[i] if i < len(outcomes) else "?",
            "price": float(prices[i]) if i < len(prices) and prices[i] else None,
            "token_id": str(tid),
        })

    return {
        "question": m.get("question") or m.get("title") or m.get("slug"),
        "slug": m.get("slug"),
        "condition_id": m.get("conditionId") or m.get("condition_id"),
        "end_date_iso": m.get("endDate") or m.get("end_date_iso"),
        "category": m.get("category"),
        "volume24hrClob": m.get("volume24hr") or m.get("volumeNum") or 0,
        "tokens": tokens,
    }


async def _fetch_clob(limit: int) -> list[dict]:
    markets: list[dict] = []
    cursor = ""
    now = datetime.now(timezone.utc)
    async with httpx.AsyncClient(timeout=15) as client:
        while len(markets) < limit:
            url = f"{CLOB_BASE}/markets"
            params = {"next_cursor": cursor} if cursor else {}
            r = await client.get(url, params=params)
            if r.status_code != 200:
                print(f"clob err: {r.status_code} {r.text[:200]}", file=sys.stderr)
                break
            payload = r.json()
            batch = payload.get("data") or []
            if not batch:
                break
            for m in batch:
                if not m.get("active") or m.get("closed"):
                    continue
                end_iso = m.get("end_date_iso")
                if end_iso:
                    try:
                        end = datetime.fromisoformat(end_iso.replace("Z", "+00:00"))
                        if end < now:
                            continue
                    except (ValueError, AttributeError):
                        pass
                markets.append(m)
                if len(markets) >= limit:
                    break
            cursor = payload.get("next_cursor") or ""
            if not cursor or cursor == "LTE=":
                break
    return markets


def _volume(m: dict) -> float:
    # Polymarket has had multiple volume fields over time.
    for key in ("volumeClob", "volume24hrClob", "volume", "volume24hr"):
        v = m.get(key)
        if v is not None:
            try:
                return float(v)
            except (TypeError, ValueError):
                pass
    return 0.0


def _filter(markets: list[dict], keyword: str | None) -> list[dict]:
    if not keyword:
        return markets
    kw = keyword.lower()
    out = []
    for m in markets:
        name = (m.get("question") or m.get("slug") or "").lower()
        category = (m.get("category") or "").lower()
        if kw in name or kw in category:
            out.append(m)
    return out


def _sort(markets: list[dict], key: str) -> list[dict]:
    if key == "volume":
        return sorted(markets, key=_volume, reverse=True)
    if key == "end":
        return sorted(markets, key=lambda m: m.get("end_date_iso") or "9999")
    return markets  # insertion order


def _print_market(m: dict) -> None:
    question = (m.get("question") or m.get("slug") or "?")[:75]
    end_iso = m.get("end_date_iso") or "-"
    vol = _volume(m)
    tokens = m.get("tokens") or []

    print(f"{BOLD}{question}{RESET}")
    print(f"  {DIM}end={end_iso}  vol24h=${vol:,.0f}  "
          f"condition_id={(m.get('condition_id') or '')[:12]}...{RESET}")

    for t in tokens:
        outcome = t.get("outcome", "?")
        price = t.get("price")
        price_str = f"{float(price):.3f}" if price is not None else "n/a"
        token_id = t.get("token_id", "")
        winner = " WINNER" if t.get("winner") else ""
        color = GREEN if outcome == "Yes" else YELLOW
        print(f"  {color}{outcome:3s}{RESET} price={price_str}  "
              f"token_id={CYAN}{token_id}{RESET}{winner}")
    print()


async def main(argv: list[str]) -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("keyword", nargs="?", default=None,
                        help="case-insensitive substring filter on question/category")
    parser.add_argument("--limit", type=int, default=50,
                        help="max active markets to fetch (default 50)")
    parser.add_argument("--sort", choices=["volume", "end", "none"], default="volume",
                        help="sort by volume (default) | end date | none")
    parser.add_argument("--show", type=int, default=20,
                        help="how many markets to print (default 20)")
    args = parser.parse_args(argv[1:])

    print(f"{DIM}fetching up to {args.limit} active Polymarket markets...{RESET}",
          file=sys.stderr)
    markets = await fetch_markets(limit=args.limit)
    markets = _filter(markets, args.keyword)
    markets = _sort(markets, args.sort)

    if not markets:
        print("no matching markets", file=sys.stderr)
        return 1

    print(f"\n{BOLD}{'=' * 80}{RESET}")
    print(f"{BOLD} {len(markets)} matches  (showing top {min(args.show, len(markets))}){RESET}")
    print(f"{BOLD}{'=' * 80}{RESET}\n")

    for m in markets[:args.show]:
        _print_market(m)

    print(f"{DIM}Copy the token_id (cyan) into config.yaml -> "
          f"platforms.polymarket.markets[].id{RESET}")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main(sys.argv)))
