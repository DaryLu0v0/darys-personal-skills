"""Read ordered metadata from a public QQ Music playlist. Standard library only."""

import argparse
import html
import json
import re
import sys
from pathlib import Path
from urllib.error import URLError
from urllib.parse import parse_qs, urlencode, urlsplit
from urllib.request import Request, urlopen


def playlist_id(source):
    source = source.strip()
    if re.fullmatch(r"[0-9]{4,20}", source):
        return source
    parsed = urlsplit(source)
    host = parsed.hostname or ""
    if parsed.scheme not in ("https", "http") or not (host == "y.qq.com" or host.endswith(".y.qq.com")):
        raise ValueError("Use a QQ Music playlist URL or its numeric playlist ID.")
    for query in (parsed.query, urlsplit(parsed.fragment).query):
        for name in ("disstid", "id"):
            for value in parse_qs(query).get(name, []):
                if re.fullmatch(r"[0-9]{4,20}", value):
                    return value
    path = re.search(r"/(?:playlist|taoge|details)/([0-9]{4,20})(?:[/.]|$)", parsed.path)
    if path:
        return path[1]
    raise ValueError("Open this QQ share link in the browser and use its final playlist URL.")


def clean(value):
    return html.unescape(str(value or "")).strip()


def read_page(identifier, offset):
    query = urlencode({
        "type": 1, "json": 1, "utf8": 1, "onlysong": 0, "disstid": identifier,
        "format": "json", "platform": "yqq", "song_begin": offset, "song_num": 100,
    })
    endpoint = "https://c.y.qq.com/qzone/fcg-bin/fcg_ucc_getcdinfo_byids_cp.fcg?"
    request = Request(endpoint + query, headers={"Referer": "https://y.qq.com/", "User-Agent": "Mozilla/5.0"})
    with urlopen(request, timeout=20) as response:
        data = json.load(response)
    lists = data.get("cdlist") or []
    if data.get("code") != 0 or not lists or not isinstance(lists[0].get("songlist"), list):
        raise ValueError("QQ did not return a public track list. Open the playlist in the signed-in QQ interface.")
    page = lists[0]
    returned_id = page.get("disstid")
    if returned_id and str(returned_id) != identifier:
        raise ValueError("QQ returned a different playlist.")
    return page


def track_row(song, position):
    album = song.get("album") or {}
    seconds = song.get("interval")
    return {
        "position": position,
        "qq_id": clean(song.get("songmid") or song.get("mid") or song.get("songid") or song.get("id")),
        "title": clean(song.get("songname") or song.get("name") or song.get("title")),
        "artists": [clean(artist["name"]) for artist in song.get("singer", []) if artist.get("name")],
        "album": clean(song.get("albumname") or album.get("name")),
        "duration_ms": int(seconds) * 1000 if str(seconds).isdigit() and int(seconds) > 0 else None,
    }


def snapshot(identifier, fetch=read_page):
    rows, pages = [], set()
    reported, title, note = None, "", ""
    while True:
        try:
            page = fetch(identifier, len(rows))
        except (OSError, ValueError) as error:
            if not rows:
                raise
            note = "QQ interrupted pagination: " + str(error)
            break
        counts = [int(page[key]) for key in ("total_song_num", "songnum") if str(page.get(key)).isdigit()]
        current_total = max(counts) if counts else None
        if rows and reported != current_total:
            note = "The reported total changed during pagination. Refresh the source before importing."
            break
        reported = current_total
        title = title or clean(page.get("dissname"))
        batch = [track_row(song, len(rows) + n) for n, song in enumerate(page["songlist"], 1)]
        signature = tuple((r["qq_id"], r["title"], tuple(r["artists"])) for r in batch)
        if not batch:
            break
        if signature in pages:
            note = "QQ repeated a page. Check the remaining rows in the signed-in QQ interface."
            break
        pages.add(signature)
        rows.extend(batch)
        if reported is None or len(rows) >= reported:
            break
    complete = not note and reported is not None and len(rows) == reported
    return {
        "source": "qq:" + identifier, "name": title, "total": reported, "complete": complete,
        "note": note or ("" if complete else "QQ's total and the observed row count could not be reconciled."),
        "tracks": rows,
    }


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", help="Public QQ playlist link or ID")
    parser.add_argument("--out", type=Path, help="Optional UTF-8 JSON snapshot path")
    args = parser.parse_args()
    try:
        result = snapshot(playlist_id(args.source))
        data = json.dumps(result, ensure_ascii=False, indent=2) + "\n"
        if args.out:
            args.out.write_text(data, encoding="utf-8")
            print(json.dumps({k: result[k] for k in ("source", "total", "complete", "note")}, ensure_ascii=True))
        else:
            sys.stdout.buffer.write(data.encode("utf-8"))
        return 0 if result["complete"] else 2
    except (OSError, URLError, ValueError) as exc:
        parser.exit(1, str(exc) + "\n")


if __name__ == "__main__":
    sys.exit(main())
