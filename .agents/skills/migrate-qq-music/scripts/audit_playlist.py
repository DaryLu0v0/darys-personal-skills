"""Compare an ordered transfer plan with a fresh Apple playlist read-back. Offline."""

import argparse
import json
import re
import sys
import unicodedata
from collections import defaultdict, deque
from pathlib import Path


def normalized(value):
    return " ".join(unicodedata.normalize("NFKC", str(value or "")).casefold().split())


def song_id(row):
    raw = str(row.get("catalog_id") or "").strip()
    if raw and not re.fullmatch(r"[0-9]+", raw):
        raise ValueError("catalog_id must be a numeric Apple song ID, or null when unavailable.")
    return raw


def evidence(row):
    artists = row.get("artists", [])
    if not isinstance(artists, list):
        raise ValueError("artists must be a JSON list of credited names.")
    key = (normalized(row.get("title")), tuple(sorted(normalized(a) for a in artists if a)), normalized(row.get("album")))
    duration = row.get("duration_ms")
    if all(key) and type(duration) is int and duration > 0:
        return key, duration
    return None, None


def check_snapshot(doc):
    if not isinstance(doc, dict) or not isinstance(doc.get("tracks"), list):
        raise ValueError("Each input must contain a tracks array.")
    if any(not isinstance(row, dict) for row in doc["tracks"]):
        raise ValueError("Each track must be a JSON object.")
    return doc.get("complete") is True and type(doc.get("total")) is int and len(doc["tracks"]) == doc["total"]


def compare(plan, observed):
    full_source, full_target = check_snapshot(plan), check_snapshot(observed)
    target = plan.get("target")
    if not isinstance(target, str) or not target.strip() or target != observed.get("target"):
        raise ValueError("Bind both inputs to the same observed Apple library playlist URL or stable ID.")
    source, dest = plan["tracks"], observed["tracks"]
    by_id, by_meta = defaultdict(deque), defaultdict(list)
    catalog = [song_id(row) for row in dest]
    meta = [evidence(row) for row in dest]
    planned_ids = [song_id(row) for row in source]
    taken, found, skipped = set(), {}, {}
    for j, (identifier, (key, duration)) in enumerate(zip(catalog, meta)):
        if identifier:
            by_id[identifier].append(j)
        if key:
            by_meta[key].append((j, duration))
    for i, row in enumerate(source):
        if row.get("skip_reason"):
            skipped[i] = str(row["skip_reason"])
        elif by_id.get(planned_ids[i]):
            j = by_id[planned_ids[i]].popleft()
            found[i] = (j, "catalog_id")
            taken.add(j)
    ambiguous = set()
    for i, row in enumerate(source):
        if i in skipped or i in found:
            continue
        key, duration = evidence(row)
        if not key:
            continue
        candidates = [j for j, other_duration in by_meta[key]
                      if j not in taken and abs(other_duration - duration) <= 2000
                      and not (planned_ids[i] and catalog[j] and planned_ids[i] != catalog[j])]
        if not candidates:
            continue
        # Differing candidate IDs or durations can identify separate recordings.
        if len({(catalog[j], meta[j][1]) for j in candidates}) != 1:
            ambiguous.add(i)
            continue
        j = candidates[0]
        found[i] = (j, "metadata")
        taken.add(j)
    eligible = [i for i in range(len(source)) if i not in skipped]
    missing = [i for i in eligible if i not in found]
    extra = [j + 1 for j in range(len(dest)) if j not in taken]
    ordered_positions = [found[i][0] for i in eligible if i in found]
    prefix = (
        full_source and full_target and not extra and not ambiguous
        and eligible[:len(dest)] == [i for i in eligible if i in found]
        and ordered_positions == list(range(len(dest)))
    )
    appendable = bool(missing) and prefix and all(planned_ids[i] for i in missing)
    exact_sequence = prefix and not missing
    return {
        "result": ("verified_with_skips" if skipped else "verified") if exact_sequence else "incomplete",
        "source_complete": full_source, "destination_complete": full_target,
        "source_read": len(source), "destination_read": len(dest),
        "confirmed": len(found), "by_catalog_id": sum(basis == "catalog_id" for _, basis in found.values()),
        "by_metadata": sum(basis == "metadata" for _, basis in found.values()),
        "verified_order": exact_sequence,
        "skipped": [{"position": i + 1, "reason": reason} for i, reason in skipped.items()],
        "unverified_source_positions": [i + 1 for i in missing],
        "ambiguous_source_positions": sorted(i + 1 for i in ambiguous),
        "extra_destination_positions": extra,
        "append_source_positions": [i + 1 for i in missing] if appendable else [],
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("plan", type=Path)
    parser.add_argument("observed", type=Path)
    args = parser.parse_args()
    try:
        plan, actual = (path.read_text(encoding="utf-8-sig") for path in (args.plan, args.observed))
        result = compare(json.loads(plan), json.loads(actual))
        sys.stdout.buffer.write((json.dumps(result, ensure_ascii=False, indent=2) + "\n").encode("utf-8"))
        return 2 if result["result"] == "incomplete" else 0
    except (OSError, ValueError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    sys.exit(main())
