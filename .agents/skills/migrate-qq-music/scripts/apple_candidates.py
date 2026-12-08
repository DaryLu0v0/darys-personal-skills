"""Find candidate recordings with Apple's public Search API. No account writes."""

import argparse
import json
import os
import re
import sys
import tempfile
import time
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode, urlsplit
from urllib.request import Request, urlopen

from audit_playlist import normalized


def search(term, country):
    query = urlencode({"term": term, "country": country, "media": "music", "entity": "song", "limit": 12})
    request = Request("https://itunes.apple.com/search?" + query, headers={"User-Agent": "QQMusicPlaylistSkill/1.0"})
    with urlopen(request, timeout=15) as response:
        records = json.load(response)["results"]
    rows = []
    for entry in records:
        identifier = str(entry.get("trackId") or "")
        if entry.get("kind") != "song" or not re.fullmatch(r"[0-9]+", identifier):
            continue
        url = entry.get("trackViewUrl") or ""
        parts = urlsplit(url)
        rows.append({
            "catalog_id": identifier, "title": entry.get("trackName"), "credit": entry.get("artistName"),
            "album": entry.get("collectionName"), "duration_ms": entry.get("trackTimeMillis"),
            "edition": entry.get("trackExplicitness"),
            "url": url if parts.scheme == "https" and parts.hostname in ("itunes.apple.com", "music.apple.com") else None,
        })
    return rows


def rank(row, candidates):
    artists = [normalized(a) for a in row.get("artists", []) if a]
    exact_credits = {separator.join(artists) for separator in (" & ", ", ", "、", " feat. ")} if artists else set()
    src_album = normalized(row.get("album"))
    src_title = normalized(row.get("title"))
    duration = row.get("duration_ms")
    scored = []
    for candidate in candidates:
        length = candidate.get("duration_ms")
        delta = abs(duration - length) if type(duration) is int and type(length) is int and min(duration, length) > 0 else None
        title_ok = bool(src_title) and src_title == normalized(candidate["title"])
        credit_ok = normalized(candidate["credit"]) in exact_credits
        album_ok = bool(src_album) and src_album == normalized(candidate["album"])
        close = delta is not None and delta <= 2000
        strong = title_ok and credit_ok and close and (album_ok or not src_album)
        evidence = dict(title=title_ok, credit=credit_ok, album=album_ok, duration_delta_ms=delta)
        scored.append(((strong, title_ok, credit_ok, album_ok, close), {**candidate, "evidence": evidence}))
    scored.sort(key=lambda item: item[0], reverse=True)
    likely_ids = {item["catalog_id"] for score, item in scored if score[0]}
    status = "review" if scored else "not_found_in_search"
    if len(likely_ids) == 1:
        status = "likely"
    return {"status": status, "candidates": [item for _, item in scored[:5]]}


def lookup_rows(rows, country, lookup=search, interval=3.2):
    cache, previous_start, results = {}, None, []
    for position, row in enumerate(rows, 1):
        title, artists = row.get("title") or "", row.get("artists") or []
        result = {"position": row.get("position", position), "qq_id": row.get("qq_id"), "title": title, "artists": artists}
        if not title or not artists:
            results.append({**result, "status": "missing_metadata", "candidates": []})
            continue
        term = title + " " + artists[0]
        if term not in cache:
            if previous_start is not None:
                time.sleep(max(0, interval - (time.monotonic() - previous_start)))
            previous_start = time.monotonic()
            try:
                cache[term] = lookup(term, country)
            except HTTPError as error:
                if error.code == 429:
                    return results, "Apple rate-limited the search. Retry later or use the signed-in Apple Music UI."
                return results, "Apple Search returned HTTP " + str(error.code) + "."
            except (OSError, ValueError, KeyError) as error:
                return results, "Apple Search stopped: " + str(error)
        results.append({**result, **rank(row, cache[term])})
    return results, None


def write_result(result, output):
    text = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
    if not output:
        sys.stdout.buffer.write(text.encode("utf-8"))
        return
    temp_path = None
    try:
        with tempfile.NamedTemporaryFile("w", dir=output.parent, encoding="utf-8", delete=False) as temp:
            temp_path = Path(temp.name)
            temp.write(text)
        os.replace(temp_path, output)
    finally:
        if temp_path:
            temp_path.unlink(missing_ok=True)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path, help="A local UTF-8 source snapshot")
    parser.add_argument("--storefront", required=True, help="Account storefront, e.g. US or CN")
    parser.add_argument("--out", type=Path, help="Optional private candidate report")
    args = parser.parse_args()
    country = args.storefront.upper()
    if not re.fullmatch("[A-Z]{2}", country):
        parser.error("Use the two-letter country code of the Apple storefront.")
    try:
        if args.out and args.source.resolve() == args.out.resolve():
            parser.error("Keep the source snapshot and candidate report in separate files.")
        source = json.loads(args.source.read_text(encoding="utf-8-sig"))
        tracks = source["tracks"]
        if not isinstance(tracks, list) or any(not isinstance(r, dict) or
                not isinstance(r.get("artists", []), list) or
                any(not isinstance(a, str) for a in r.get("artists", [])) for r in tracks):
            raise ValueError("The input needs a tracks array with artists as lists of names.")
        candidates, error = lookup_rows(tracks, country)
        result = {"storefront": country, "source": source.get("source"), "source_rows": len(tracks),
                  "searched_rows": len(candidates), "search_complete": error is None,
                  "error": error, "tracks": candidates}
        write_result(result, args.out)
        return 2 if error else 0
    except (OSError, ValueError, KeyError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    sys.exit(main())
