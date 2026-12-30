"""Builds a static Stremio/Nuvio catalogue addon from IMDb scores and TMDB details.

Rules live in playlists.json. Needs the TMDB_API_KEY environment variable.
Uses only the Python standard library.
"""
import csv
import gzip
import html
import json
import os
import shutil
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from pathlib import Path

IMDB = "https://datasets.imdbws.com/"
TMDB = "https://api.themoviedb.org/3"
IMG = "https://image.tmdb.org/t/p/"
PAGE = 100            # films per page, the Stremio standard
RECENT_DAYS = 730     # only films newer than this need a digital-release check
HOME_RELEASES = {4, 5, 6}  # TMDB release types: digital, physical, TV
OUT = Path("site")


def imdb_rows(filename):
    """Stream one of IMDb's daily files, row by row."""
    req = urllib.request.Request(IMDB + filename, headers={"User-Agent": "nuvio-playlists"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        with gzip.open(resp, "rt", encoding="utf-8", newline="") as text:
            yield from csv.DictReader(text, delimiter="\t", quoting=csv.QUOTE_NONE)


def tmdb(path, **params):
    """Call TMDB with retries. Errors never include the key."""
    key = os.environ["TMDB_API_KEY"].strip()
    headers = {"Accept": "application/json"}
    if key.startswith("eyJ"):          # long "read access token"
        headers["Authorization"] = "Bearer " + key
    else:                              # short API key
        params["api_key"] = key
    url = f"{TMDB}{path}?{urllib.parse.urlencode(params)}"
    problem = "unknown error"
    for attempt in range(5):
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=30) as r:
                return json.load(r)
        except urllib.error.HTTPError as e:
            if e.code == 401:
                raise RuntimeError("TMDB rejected the key. Check the TMDB_API_KEY secret.") from None
            if e.code == 404:
                return {}
            problem = f"HTTP {e.code}"
        except (urllib.error.URLError, TimeoutError, ConnectionError, json.JSONDecodeError) as e:
            problem = type(e).__name__
        time.sleep(2 ** attempt)
    raise RuntimeError(f"TMDB failed for {path}: {problem}")


def passes_score(p, film):
    return film["rating"] > p["rating_above"] and film["votes"] >= p["min_votes"]


def passes_genre(p, film):
    """IMDb's file lists only three genres per film, so TMDB's genres count too."""
    wanted_imdb, wanted_tmdb = set(p.get("genres", [])), set(p.get("tmdb_genres", []))
    if not wanted_imdb and not wanted_tmdb:
        return True
    return bool(wanted_imdb & set(film["genres"]) or wanted_tmdb & set(film.get("tmdb_genres", [])))


def load_scored_films(playlists):
    """Every film on IMDb that meets at least one playlist's score and vote rules."""
    low_rating = min(p["rating_above"] for p in playlists)
    low_votes = min(p["min_votes"] for p in playlists)
    scores = {}
    for r in imdb_rows("title.ratings.tsv.gz"):
        rating, votes = float(r["averageRating"]), int(r["numVotes"])
        if rating > low_rating and votes >= low_votes:
            scores[r["tconst"]] = (rating, votes)
    films = {}
    for r in imdb_rows("title.basics.tsv.gz"):
        if r["tconst"] not in scores or r["titleType"] not in ("movie", "tvMovie") or r["isAdult"] == "1":
            continue
        rating, votes = scores[r["tconst"]]
        film = {"id": r["tconst"], "name": r["primaryTitle"],
                "genres": [] if r["genres"] == "\\N" else r["genres"].split(","),
                "rating": rating, "votes": votes}
        if any(passes_score(p, film) for p in playlists):
            films[film["id"]] = film
    return films


def discover(playlists, today):
    """TMDB ids of films that TMDB puts in a playlist's genres."""
    ids = set()
    for p in playlists:
        if not p.get("tmdb_genres"):
            continue
        for language in p.get("original_languages") or [None]:
            query = {"with_genres": "|".join(map(str, p["tmdb_genres"])), "vote_count.gte": max(10, p["min_votes"] // 400),
                     "primary_release_date.lte": today.isoformat(), "sort_by": "primary_release_date.desc"}
            if language:
                query["with_original_language"] = language
            page = pages = 1
            while page <= pages:
                data = tmdb("/discover/movie", page=page, **query)
                ids.update(m["id"] for m in data.get("results", []))
                pages = min(data.get("total_pages", 1), 500)
                page += 1
    return ids


def find_tmdb_id(imdb_id):
    found = tmdb(f"/find/{imdb_id}", external_source="imdb_id").get("movie_results") or []
    return found[0]["id"] if found else None


def is_at_home(m, today):
    """Released on digital, disc or TV anywhere, or listed on a streaming or rental service."""
    if m["release_date"] < (today - timedelta(days=RECENT_DAYS)).isoformat():
        return True
    for country in m.get("release_dates", {}).get("results", []):
        for d in country["release_dates"]:
            if d["type"] in HOME_RELEASES and d["release_date"][:10] <= today.isoformat():
                return True
    providers = m.get("watch/providers", {}).get("results", {})
    return any(kind in offer for offer in providers.values() for kind in ("flatrate", "free", "ads", "rent"))


def add_tmdb(tmdb_id, scored, today):
    """Join TMDB's details to the film's IMDb score. None if it can't be used."""
    m = tmdb(f"/movie/{tmdb_id}", append_to_response="release_dates,watch/providers")
    film = scored.get(m.get("imdb_id"))
    released = m.get("release_date") or ""
    if not film or not released or released > today.isoformat():
        return None
    return {**film, "tmdb_genres": [g["id"] for g in m.get("genres", [])],
            "language": m.get("original_language"), "released": released, "at_home": is_at_home(m, today),
            "poster": m.get("poster_path"), "backdrop": m.get("backdrop_path"),
            "overview": m.get("overview") or ""}


def select(p, films):
    chosen = [f for f in films if passes_score(p, f) and passes_genre(p, f)
              and (not p.get("original_languages") or f["language"] in p["original_languages"])
              and (f["at_home"] or not p.get("digital_only"))]
    keys = {"newest": lambda f: (f["released"], f["votes"]),
            "rating": lambda f: (f["rating"], f["votes"]),
            "votes": lambda f: f["votes"]}
    return sorted(chosen, key=keys[p.get("sort", "newest")], reverse=True)


def to_meta(f):
    meta = {"id": f["id"], "type": "movie", "name": f["name"], "posterShape": "poster",
            "releaseInfo": f["released"][:4], "imdbRating": f"{f['rating']:.1f}",
            "genres": f["genres"], "description": f["overview"]}
    if f["poster"]:
        meta["poster"] = IMG + "w500" + f["poster"]
    if f["backdrop"]:
        meta["background"] = IMG + "w1280" + f["backdrop"]
    return meta


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def write_site(config, results, today):
    shutil.rmtree(OUT, ignore_errors=True)
    write_json(OUT / "manifest.json", {
        "id": "community.my-nuvio-playlists",
        "version": f"1.{today:%Y%m%d}.0",
        "name": config["addon_name"],
        "description": "Personal film playlists by IMDb score. Rebuilt daily.",
        "resources": ["catalog"], "types": ["movie"], "idPrefixes": ["tt"],
        "catalogs": [{"type": "movie", "id": p["id"], "name": p["name"],
                      "extra": [{"name": "skip", "isRequired": False}]} for p in config["playlists"]]})
    for p in config["playlists"]:
        metas = [to_meta(f) for f in results[p["id"]]]
        base = OUT / "catalog" / "movie"
        write_json(base / f"{p['id']}.json", {"metas": metas[:PAGE]})
        for skip in range(0, len(metas), PAGE):
            write_json(base / p["id"] / f"skip={skip}.json", {"metas": metas[skip:skip + PAGE]})
        write_json(base / p["id"] / f"skip={len(metas)}.json", {"metas": []})  # end of list
    rows = "".join(f"<li>{html.escape(p['name'])}: {len(results[p['id']])} films</li>"
                   for p in config["playlists"])
    (OUT / "index.html").write_text(f"""<!doctype html><html lang="en"><meta charset="utf-8">
<meta name="viewport" content="width=device-width"><title>{html.escape(config['addon_name'])}</title>
<body style="font:18px/1.5 system-ui;max-width:36rem;margin:2rem auto;padding:0 1rem">
<h1>{html.escape(config['addon_name'])}</h1><p>Last updated {today:%d %B %Y}</p><ul>{rows}</ul>
<p>Addon link for Nuvio:</p><p><a id="m" href="manifest.json">manifest.json</a></p>
<script>m.textContent=m.href</script>
<p><small>Information courtesy of IMDb (https://www.imdb.com). Used with permission.
This product uses the TMDB API but is not endorsed or certified by TMDB.</small></p>
""", encoding="utf-8")


def main():
    if not os.environ.get("TMDB_API_KEY", "").strip():
        sys.exit("TMDB_API_KEY is missing. Add it under Settings > Secrets and variables > Actions.")
    today = date.today()
    config = json.loads(Path("playlists.json").read_text(encoding="utf-8"))
    playlists = config["playlists"]
    scored = load_scored_films(playlists)
    by_imdb = [f["id"] for f in scored.values()
               if any(passes_score(p, f) and passes_genre(p, f) for p in playlists)]
    with ThreadPoolExecutor(12) as pool:
        ids = {i for i in pool.map(find_tmdb_id, by_imdb) if i} | discover(playlists, today)
        print(f"{len(scored)} films pass on score, {len(ids)} to check on TMDB")
        found = pool.map(lambda i: add_tmdb(i, scored, today), sorted(ids))
        films = list({f["id"]: f for f in found if f}.values())
    results = {p["id"]: select(p, films) for p in config["playlists"]}
    for p in config["playlists"]:
        print(f"{p['name']}: {len(results[p['id']])} films")
        if not results[p["id"]]:   # stop here, so yesterday's working list stays online
            sys.exit(f"'{p['name']}' came out empty, so nothing was published.")
    write_site(config, results, today)


if __name__ == "__main__":
    main()
