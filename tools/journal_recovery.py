#!/usr/bin/env python3
"""Inspect and convert the TradeLog Pro recovery export.

The browser journal (`indexhtml-olive-delta.vercel.app`) stores trades in
``localStorage['tradingJournal_pro']``. When that write failed, the only copy
left was the JSON export committed here as ``gold-journal-recovery.json``, whose
``trades`` field is the *stringified* array (not a JSON array), with screenshots
inlined as base64 JPEG data URLs.

Subcommands
-----------
``check``    Validate every trade, report anomalies, and estimate the browser
             storage cost that caused the failed save.
``csv``      Write a CSV both local analyzers can read
             (`Date,Pair,Direction,Setup,Entry,Stop,Target,Exit,PL_R,…`).
``slim``     Write the export again without screenshots (small enough to upload
             as a cloud backup or to keep in git).
``restore``  Print the browser-console snippet that puts these trades back into
             localStorage on the journal origin.

Usage
-----
    python tools/journal_recovery.py check
    python tools/journal_recovery.py csv   --out journal_trades.csv
    python tools/journal_recovery.py slim  --out journal-recovery-slim.json
    python tools/journal_recovery.py restore
"""

from __future__ import annotations

import argparse
import base64
import binascii
import collections
import csv
import json
import sys
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any, Iterable

REPO_ROOT = Path(__file__).resolve().parents[1]
DEFAULT_SOURCE = REPO_ROOT / "gold-journal-recovery.json"

STORAGE_KEY = "tradingJournal_pro"
# Chrome's per-origin DOM storage budget is commonly quoted as 5 MB and measured
# in UTF-16 code units, so a saved string costs roughly 2 bytes per character.
LOCALSTORAGE_BUDGET_BYTES = 5 * 1024 * 1024

CSV_COLUMNS = [
    "Date",
    "Pair",
    "Direction",
    "Setup",
    "Entry",
    "Stop",
    "Target",
    "Exit",
    "PL_R",
    "Timeframe",
    "Session",
    "Emotion",
    "Mistake",
    "Notes",
]

SYMBOL_MAP = {
    "GOLDXAU/USD": "XAUUSD",
    "XAU/USD": "XAUUSD",
    "SILVERXAG/USD": "XAGUSD",
    "XAG/USD": "XAGUSD",
    "BTC/USD": "BTCUSD",
    "ETH/USD": "ETHUSD",
}

SESSION_MAP = {
    "asian": "Asian",
    "london": "London",
    "new-york": "New York",
    "ny": "New York",
    "ldn/ny overlap": "LDN/NY Overlap",
}

EMOTION_EMOJI = "😎😌😰🤑😫😤🧘😬"


# --------------------------------------------------------------------------- #
# Loading
# --------------------------------------------------------------------------- #
def load_export(path: Path) -> dict[str, Any]:
    """Return the export with ``trades`` decoded into a list of dicts."""
    raw = json.loads(path.read_text(encoding="utf-8"))
    if isinstance(raw, list):
        raw = {"trades": raw, "origin": None, "backup": None}

    trades = raw.get("trades")
    if isinstance(trades, str):
        trades = json.loads(trades)
    if not isinstance(trades, list):
        raise ValueError("Export has no decodable 'trades' array")
    raw["trades"] = trades
    return raw


def normalise_symbol(value: Any) -> str:
    text = str(value or "").strip().upper().replace(" ", " ")
    compact = text.replace(" ", "")
    if compact in SYMBOL_MAP:
        return SYMBOL_MAP[compact]
    if "/" in compact:
        return compact.replace("/", "")
    return compact or "UNSPECIFIED"


def normalise_direction(value: Any) -> str:
    text = str(value or "").strip().lower()
    if text in {"sell", "short", "s"}:
        return "SHORT"
    if text in {"buy", "long", "b"}:
        return "LONG"
    return "UNSPECIFIED"


def normalise_session(value: Any) -> str:
    text = str(value or "").strip().lower()
    return SESSION_MAP.get(text, str(value or "").strip().title() or "Unspecified")


def normalise_emotion(value: Any) -> str:
    text = str(value or "").strip()
    for emoji in EMOTION_EMOJI:
        text = text.replace(emoji, "")
    text = text.strip(" -–—")
    return text or "Unspecified"


def parse_moment(value: Any) -> datetime | None:
    if not value:
        return None
    text = str(value).strip().replace("Z", "+00:00")
    try:
        moment = datetime.fromisoformat(text)
    except ValueError:
        return None
    if moment.tzinfo is None:
        moment = moment.replace(tzinfo=timezone.utc)
    return moment


def local_date(trade: dict[str, Any], offset: timedelta) -> datetime | None:
    """Journal-local open time.

    Extension rows carry a UTC ``openedAt``; the 16 pre-extension rows only have
    ``date`` plus an ``hour`` that is already journal-local, so it is used as-is.
    """
    opened = parse_moment(trade.get("openedAt"))
    if opened is not None:
        return opened.astimezone(timezone(offset))
    day = parse_moment(trade.get("date"))
    if day is None:
        return None
    hour = trade.get("hour")
    if isinstance(hour, (int, float)) and 0 <= int(hour) <= 23:
        return day.replace(hour=int(hour), second=0, microsecond=0)
    return day


def has_real_timestamps(trade: dict[str, Any]) -> bool:
    return bool(trade.get("openedAt") and trade.get("closedAt"))


def external_id(trade: dict[str, Any]) -> str:
    """Keep extension IDs; give the 16 pre-extension rows a stable ID."""
    value = trade.get("externalId")
    if value:
        return str(value)
    return f"legacy:{trade.get('id')}"


def expected_outcome(trade: dict[str, Any]) -> str:
    pnl = float(trade.get("pnl") or 0)
    if abs(pnl) < 0.005:
        return "be"
    return "win" if pnl > 0 else "loss"


def sized(trade: dict[str, Any], key: str) -> int:
    """Size of a stored trade as UTF-16-ish characters, screenshots included."""
    try:
        return len(json.dumps(trade, separators=(",", ":")))
    except (TypeError, ValueError):  # pragma: no cover - defensive
        return 0


# --------------------------------------------------------------------------- #
# check
# --------------------------------------------------------------------------- #
def check(path: Path, offset: timedelta) -> int:
    export = load_export(path)
    trades: list[dict[str, Any]] = export["trades"]
    problems: list[str] = []

    ids = [trade.get("id") for trade in trades]
    dup_ids = [key for key, count in collections.Counter(ids).items() if count > 1]
    if dup_ids:
        problems.append(f"duplicate trade ids: {dup_ids}")

    ext_ids = [trade.get("externalId") for trade in trades if trade.get("externalId")]
    dup_ext = [key for key, count in collections.Counter(ext_ids).items() if count > 1]
    if dup_ext:
        problems.append(f"duplicate externalIds: {dup_ext}")

    missing_core: list[Any] = []
    bad_moments: list[Any] = []
    outcome_conflicts: list[tuple[Any, str, float, str]] = []
    bad_images: list[Any] = []
    screenshot_bytes = 0
    with_screenshot = 0

    for trade in trades:
        for field in ("date", "symbol", "dir", "entry", "exit", "pnl"):
            if trade.get(field) in (None, ""):
                missing_core.append((trade.get("id"), field))
        opened = parse_moment(trade.get("openedAt"))
        closed = parse_moment(trade.get("closedAt"))
        if has_real_timestamps(trade) and (opened is None or closed is None or closed < opened):
            bad_moments.append(trade.get("id"))
        if trade.get("outcome") != expected_outcome(trade):
            outcome_conflicts.append(
                (trade.get("id"), str(trade.get("outcome")), float(trade.get("pnl") or 0), expected_outcome(trade))
            )
        shot = trade.get("screenshot")
        if shot:
            with_screenshot += 1
            try:
                payload = shot.split(",", 1)[1]
                blob = base64.b64decode(payload, validate=True)
            except (IndexError, binascii.Error):
                bad_images.append(trade.get("id"))
                continue
            screenshot_bytes += len(blob)
            if not blob.endswith(b"\xff\xd9"):
                bad_images.append(trade.get("id"))

    stored_chars = sized(trades, "trades")
    stored_bytes = stored_chars * 2
    share = stored_bytes / LOCALSTORAGE_BUDGET_BYTES * 100

    pnls = [float(trade.get("pnl") or 0) for trade in trades]
    rs = [float(trade.get("realR") or 0) for trade in trades]
    dates = sorted(str(trade.get("date")) for trade in trades if trade.get("date"))
    outcomes = collections.Counter(str(trade.get("outcome")) for trade in trades)

    if missing_core:
        problems.append(f"trades missing core fields: {missing_core}")
    if bad_moments:
        problems.append(f"trade timestamps unusable or reversed: {bad_moments}")
    if bad_images:
        problems.append(f"screenshots that are not valid JPEG: {bad_images}")
    if outcome_conflicts:
        problems.append(f"{len(outcome_conflicts)} trades whose outcome contradicts their P&L")

    print(f"source            : {path}")
    print(f"journal origin    : {export.get('origin')}")
    print(f"cloud backup field: {export.get('backup')!r}")
    print(f"trades            : {len(trades)}")
    if dates:
        print(f"date range        : {dates[0]} -> {dates[-1]}")
    print(f"outcomes          : {dict(outcomes)}")
    print(f"net P&L / net R   : {sum(pnls):+.2f} / {sum(rs):+.2f}R")
    print(f"screenshots       : {with_screenshot} stored, {screenshot_bytes / 1024 / 1024:.2f} MiB decoded")
    print(
        f"localStorage cost : {stored_chars:,} chars ~= {stored_bytes / 1024 / 1024:.2f} MiB "
        f"({share:.0f}% of a 5 MiB origin budget) for the trades key alone"
    )
    print(f"without images    : {sized([{k: v for k, v in t.items() if k != 'screenshot'} for t in trades], 'x') * 2 / 1024:.0f} KiB")

    if outcome_conflicts:
        print("\noutcome contradictions (stored vs P&L):")
        for trade_id, stored, pnl, expected in outcome_conflicts:
            print(f"  id={trade_id} stored={stored!r} pnl={pnl:+.2f} -> expected {expected!r}")

    if problems:
        print("\nPROBLEMS")
        for problem in problems:
            print(f"  - {problem}")
    no_timestamps = [trade.get("id") for trade in trades if not has_real_timestamps(trade)]
    if no_timestamps:
        print(
            f"\nNOTE {len(no_timestamps)} pre-extension rows have no openedAt/closedAt and no duration; "
            "they are dated by `date` + local `hour`."
        )
    if problems:
        return 1

    print("\nNo structural problems found.")
    return 0


# --------------------------------------------------------------------------- #
# csv
# --------------------------------------------------------------------------- #
def to_row(trade: dict[str, Any], offset: timedelta) -> dict[str, Any]:
    moment = local_date(trade, offset)
    stored_outcome = str(trade.get("outcome") or "")
    expected = expected_outcome(trade)
    notes = [
        f"exec={trade.get('exec', '')}",
        f"bias={trade.get('bias', '')}",
        f"management={trade.get('mgmt', '')}",
        f"status={trade.get('status', '')}",
        f"outcome={stored_outcome}" + ("" if stored_outcome == expected else f" (P&L says {expected})"),
        f"rTarget={trade.get('rTarget', '')}",
        f"plannedR={trade.get('plannedR', '')}",
        f"lots={trade.get('lots', '')}",
        f"durationMin={trade.get('dur', '')}",
        f"externalId={external_id(trade)}",
        f"openedAt={trade.get('openedAt', '')}",
        f"closedAt={trade.get('closedAt', '')}",
        f"category={trade.get('cat', '')}",
        f"screenshot={'yes' if trade.get('screenshot') else 'no'}",
    ]
    if trade.get("notes"):
        notes.insert(0, str(trade["notes"]).strip())
    return {
        "Date": moment.strftime("%Y-%m-%d %H:%M") if moment else str(trade.get("date") or ""),
        "Pair": normalise_symbol(trade.get("symbol")),
        "Direction": normalise_direction(trade.get("dir")),
        "Setup": str(trade.get("entryType") or "Unspecified").strip(),
        "Entry": trade.get("entry"),
        "Stop": trade.get("sl"),
        "Target": trade.get("tp"),
        "Exit": trade.get("exit"),
        "PL_R": trade.get("realR"),
        "Timeframe": ("" if str(trade.get("tf") or "").strip() in {"", "—", "-"} else trade.get("tf")),
        "Session": normalise_session(trade.get("sess")),
        "Emotion": normalise_emotion(trade.get("emotion")),
        "Mistake": str(trade.get("mist") or "None").strip() or "None",
        "Notes": " | ".join(part for part in notes if part and not part.endswith("=")),
    }


def export_csv(path: Path, out: Path, offset: timedelta) -> int:
    trades = load_export(path)["trades"]
    rows = sorted((to_row(trade, offset) for trade in trades), key=lambda row: row["Date"])
    out.parent.mkdir(parents=True, exist_ok=True)
    with out.open("w", newline="", encoding="utf-8") as handle:
        writer = csv.DictWriter(handle, fieldnames=CSV_COLUMNS)
        writer.writeheader()
        writer.writerows(rows)
    net_r = sum(float(row["PL_R"] or 0) for row in rows)
    print(f"wrote {len(rows)} trades to {out} (net {net_r:+.2f}R, timezone UTC{offset})")
    return 0


# --------------------------------------------------------------------------- #
# slim
# --------------------------------------------------------------------------- #
def export_slim(path: Path, out: Path) -> int:
    export = load_export(path)
    slim_trades = [{key: value for key, value in trade.items() if key != "screenshot"} for trade in export["trades"]]
    payload = {
        "origin": export.get("origin"),
        "exportedFrom": str(path.name),
        "note": "Screenshots removed; recover them from the original export if needed.",
        "trades": json.dumps(slim_trades, separators=(",", ":")),
        "backup": export.get("backup"),
    }
    out.parent.mkdir(parents=True, exist_ok=True)
    out.write_text(json.dumps(payload, indent=2), encoding="utf-8")
    print(f"wrote {len(slim_trades)} screenshot-free trades to {out} ({out.stat().st_size / 1024:.0f} KiB)")
    return 0


# --------------------------------------------------------------------------- #
# restore
# --------------------------------------------------------------------------- #
RESTORE_SNIPPET = """
/* Paste this into the DevTools console on the journal page (one tab only), then
 * pick the recovery JSON. It merges instead of overwriting, so a second run is
 * safe. If saving hits the storage quota it downloads a full backup, retries
 * without screenshots, and leaves them in the downloaded file. */
(async () => {
  const KEY = '%(key)s';
  const download = (name, text) => {
    const a = Object.assign(document.createElement('a'), {
      href: URL.createObjectURL(new Blob([text], { type: 'application/json' })),
      download: name,
    });
    a.click();
    URL.revokeObjectURL(a.href);
  };
  const pick = await new Promise(resolve => {
    const input = Object.assign(document.createElement('input'), { type: 'file', accept: '.json' });
    input.onchange = () => resolve(input.files[0]);
    input.click();
  });
  const parsed = JSON.parse(await pick.text());
  const raw = parsed.trades ?? parsed;
  const trades = typeof raw === 'string' ? JSON.parse(raw) : raw;
  const idOf = t => t.externalId || `legacy:${t.id}`;
  const before = localStorage.getItem(KEY);
  if (before) download(`journal-before-restore-${Date.now()}.json`, before);
  const current = JSON.parse(before || '[]');
  const seen = new Set(current.map(idOf));
  const incoming = trades.filter(t => !seen.has(idOf(t)));
  const merged = current.concat(incoming);
  const save = list => localStorage.setItem(KEY, JSON.stringify(list));
  try {
    save(merged);
    console.log(`restored ${incoming.length} trades; journal now holds ${merged.length}`);
    return location.reload();
  } catch (error) {
    console.error('save failed:', error.name, error.message);
    download(`journal-full-backup-${Date.now()}.json`, JSON.stringify({ trades: merged }));
    console.warn('Saved a full backup to your downloads; retrying without screenshots.');
  }
  const slim = merged.map(({ screenshot, ...rest }) => rest);
  try {
    save(slim);
    console.warn(
      `restored ${incoming.length} trades without screenshots; journal now holds ${slim.length}. ` +
      'Screenshots are in the downloaded backup — upload them to the tc-media bucket instead of localStorage.'
    );
    return location.reload();
  } catch (error) {
    console.error('still cannot save:', error.name, error.message);
    console.warn('Free space first: delete unused entries under Application → Local Storage, then re-run.');
  }
})();
""".strip()


def restore(path: Path) -> int:
    trades = load_export(path)["trades"]
    chars = sized(trades, "trades")
    print(f"Restores {len(trades)} trades ({chars:,} chars ~= {chars * 2 / 1024 / 1024:.2f} MiB) into '{STORAGE_KEY}'.\n")
    print(RESTORE_SNIPPET % {"key": STORAGE_KEY})
    print(
        "\nIf setItem still throws QuotaExceededError, the screenshots are the problem, not the trades:\n"
        f"  python tools/journal_recovery.py slim --out {'journal-recovery-slim.json'}"
    )
    return 0


# --------------------------------------------------------------------------- #
def main(argv: Iterable[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--source", type=Path, default=DEFAULT_SOURCE, help="recovery export (default: %(default)s)")
    parser.add_argument("--tz-offset", type=float, default=2.0, help="journal local UTC offset in hours (default: 2, SAST)")
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check", help="validate trades and storage cost")
    csv_parser = sub.add_parser("csv", help="export analyzer-ready CSV")
    csv_parser.add_argument("--out", type=Path, default=REPO_ROOT / "journal_trades.csv")
    slim_parser = sub.add_parser("slim", help="export without screenshots")
    slim_parser.add_argument("--out", type=Path, default=REPO_ROOT / "journal-recovery-slim.json")
    sub.add_parser("restore", help="print the browser restore snippet")

    args = parser.parse_args(list(argv) if argv is not None else None)
    offset = timedelta(hours=args.tz_offset)
    if not args.source.exists():
        print(f"source not found: {args.source}", file=sys.stderr)
        return 2
    if args.command == "check":
        return check(args.source, offset)
    if args.command == "csv":
        return export_csv(args.source, args.out, offset)
    if args.command == "slim":
        return export_slim(args.source, args.out)
    return restore(args.source)


if __name__ == "__main__":
    raise SystemExit(main())
