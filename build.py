"""Builds a static Stremio/Nuvio catalogue addon from IMDb scores and TMDB details.

Rules live in playlists.json. Needs the TMDB_API_KEY environment variable.
Uses only the Python standard library.
"""
import csv
import gzip
import html
import http.client
import json
import os
import re
import shutil
import sys
import threading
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
MEMORY = "memory.json.gz"  # TMDB details saved with the site, so each build only looks up what's new
REFRESH_DAYS = 60          # refresh saved details older than this, a share each day (TMDB allows six months)
REFRESH_SHARE = 60         # one sixtieth of the saved films per build, so all are renewed by day 120
TIME_LIMIT = 13 * 60       # stop new lookups here; Cloudflare stops a build at 20 minutes
WORKERS = 24
START = time.monotonic()
local = threading.local()


def imdb_rows(filename):
    """Stream one of IMDb's daily files, row by row."""
    req = urllib.request.Request(IMDB + filename, headers={"User-Agent": "nuvio-playlists"})
    with urllib.request.urlopen(req, timeout=120) as resp:
        with gzip.open(resp, "rt", encoding="utf-8", newline="") as text:
            yield from csv.DictReader(text, delimiter="\t", quoting=csv.QUOTE_NONE)


def tmdb(path, **params):
    """Call TMDB with retries, reusing one connection per thread. Errors never include the key."""
    key = os.environ["TMDB_API_KEY"].strip()
    headers = {"Accept": "application/json"}
    if key.startswith("eyJ"):          # long "read access token"
        headers["Authorization"] = "Bearer " + key
    else:                              # short API key
        params["api_key"] = key
    base = urllib.parse.urlsplit(TMDB)
    kind = http.client.HTTPSConnection if base.scheme == "https" else http.client.HTTPConnection
    problem = "unknown error"
    for attempt in range(6):
        try:
            if getattr(local, "conn", None) is None:
                local.conn = kind(base.netloc, timeout=30)
            local.conn.request("GET", f"{base.path}{path}?{urllib.parse.urlencode(params)}", headers=headers)
            r = local.conn.getresponse()
            body = r.read()
            if r.status == 200:
                return json.loads(body)
            if r.status == 401:
                sys.exit("TMDB rejected the key. Check TMDB_API_KEY.")
            if r.status == 404:
                return {}
            problem = f"HTTP {r.status}"
        except (OSError, http.client.HTTPException, json.JSONDecodeError) as e:
            problem = type(e).__name__
        if getattr(local, "conn", None):
            local.conn.close()
        local.conn = None
        time.sleep(2 ** attempt / 2)
    raise RuntimeError(f"TMDB failed for {path}: {problem}")


def passes_score(p, film):
    return film["rating"] > p.get("rating_above", 0) and film["votes"] >= p.get("min_votes", 0)


def passes_genre(p, film):
    """IMDb's file lists only three genres per film, so TMDB's genres count too."""
    imdb, tm = set(film["genres"]), set(film.get("tmdb_genres", []))
    if imdb & set(p.get("not_genres", [])) or tm & set(p.get("not_tmdb_genres", [])):
        return False
    wanted_imdb, wanted_tmdb = set(p.get("genres", [])), set(p.get("tmdb_genres", []))
    return not (wanted_imdb or wanted_tmdb) or bool(wanted_imdb & imdb or wanted_tmdb & tm)


def passes_dub(p, film):
    """No free source confirms dubs, so this goes by the Hindi titles IMDb lists.

    "marked": IMDb notes a dubbed version, or gives a title in Hindi script.
    "likely": also a different Hindi title, or a well-known film with a Hindi listing.
    """
    wanted = p.get("hindi_dub")
    return not wanted or film["hindi"] == "marked" or (wanted == "likely" and film["hindi"] == "likely")


def passes_language(p, film):
    language = film["language"]
    return ((not p.get("original_languages") or language in p["original_languages"])
            and language not in p.get("not_languages", []))


def load_hindi_titles():
    """Hindi titles from IMDb's (very large) file of alternative titles: {id: [(title, note)]}."""
    titles = {}
    req = urllib.request.Request(IMDB + "title.akas.tsv.gz", headers={"User-Agent": "nuvio-playlists"})
    with urllib.request.urlopen(req, timeout=120) as resp, gzip.open(resp) as lines:
        for line in lines:
            if b"\thi\t" in line:
                c = line.decode("utf-8").rstrip("\n").split("\t")
                if c[4] == "hi":
                    titles.setdefault(c[0], []).append((c[2], c[6]))
    return titles


def hindi_evidence(titles, own_names, votes):
    if any("dub" in note or re.search("[\u0900-\u097f]", title) for title, note in titles):
        return "marked"
    plain = {re.sub(r"\W", "", n.lower()) for n in own_names}
    if titles and (votes >= 10000 or any(re.sub(r"\W", "", t.lower()) not in plain for t, _ in titles)):
        return "likely"
    return ""


def load_scored_films(playlists):
    """Every film on IMDb that meets at least one playlist's score and vote rules."""
    scores = {}
    for r in imdb_rows("title.ratings.tsv.gz"):
        film = {"rating": float(r["averageRating"]), "votes": int(r["numVotes"])}
        if any(passes_score(p, film) for p in playlists):
            scores[r["tconst"]] = film
    hindi = load_hindi_titles() if any(p.get("hindi_dub") for p in playlists) else {}
    films = {}
    for r in imdb_rows("title.basics.tsv.gz"):
        i = r["tconst"]
        if i not in scores or r["titleType"] not in ("movie", "tvMovie") or r["isAdult"] == "1":
            continue
        films[i] = {**scores[i], "id": i, "name": r["primaryTitle"],
                    "genres": [] if r["genres"] == "\\N" else r["genres"].split(","),
                    "hindi": hindi_evidence(hindi.get(i, []), (r["primaryTitle"], r["originalTitle"]),
                                            scores[i]["votes"])}
    return films


def load_memory(config):
    """What earlier builds learnt. Stops the build if it can't be read, so films don't vanish for a day."""
    empty = {"films": {}, "ids": {}}
    if not config.get("site_url"):
        return empty
    req = urllib.request.Request(f"{config['site_url']}/{MEMORY}?t={int(time.time())}",
                                 headers={"User-Agent": "nuvio-playlists"})
    for attempt in range(5):
        try:
            with urllib.request.urlopen(req, timeout=60) as r:
                raw = r.read()
            if raw[:2] == b"\x1f\x8b":
                return json.loads(gzip.decompress(raw))
            return json.loads(raw) if raw[:1] == b"{" else empty   # a web page means nothing is saved yet
        except urllib.error.HTTPError as e:
            if e.code == 404:
                return empty
        except OSError:
            pass
        time.sleep(2 ** attempt)
    sys.exit("The saved film details could not be read, so nothing was published.")


def run(pool, job, items):
    """Run lookups until the time limit. Returns how many were left for the next build."""
    problems = []

    def one(item):
        if time.monotonic() - START > TIME_LIMIT:
            return 1
        try:
            job(item)
        except RuntimeError as e:
            problems.append(str(e))
            if len(problems) > 50:
                raise
            return 1
        return 0
    left = sum(pool.map(one, items))
    if problems:
        print(f"{len(problems)} lookups failed, for example: {problems[0]}")
    return left


def discover(p, today):
    """TMDB ids of films that TMDB puts in a playlist's genres or languages."""
    ids = set()
    for language in p.get("original_languages") or [None]:
        query = {"vote_count.gte": p.get("tmdb_min_votes", max(10, p.get("min_votes", 0) // 400)),
                 "primary_release_date.lte": today.isoformat(), "sort_by": "primary_release_date.desc"}
        if p.get("tmdb_genres"):
            query["with_genres"] = "|".join(map(str, p["tmdb_genres"]))
        if language:
            query["with_original_language"] = language
        page = pages = 1
        while page <= pages:
            data = tmdb("/discover/movie", page=page, **query)
            ids.update(m["id"] for m in data.get("results", []))
            pages = min(data.get("total_pages", 1), 500)
            page += 1
    return ids


def is_old(released, today):
    return released < (today - timedelta(days=RECENT_DAYS)).isoformat()


def is_at_home(m, today):
    """Released on digital, disc or TV anywhere, or listed on a streaming or rental service."""
    if is_old(m["release_date"], today):
        return True
    for country in m.get("release_dates", {}).get("results", []):
        for d in country["release_dates"]:
            if d["type"] in HOME_RELEASES and d["release_date"][:10] <= today.isoformat():
                return True
    providers = m.get("watch/providers", {}).get("results", {})
    return any(kind in offer for offer in providers.values() for kind in ("flatrate", "free", "ads", "rent"))


def look_up(memory, scored, today, pool, playlists):
    """Fill the memory with TMDB's details for every film a playlist might need."""
    films, ids = memory["films"], memory["ids"]
    def save(m, imdb_id, at_home):
        released = m.get("release_date") or ""
        films[str(m["id"])] = {
            "imdb": imdb_id, "checked": today.isoformat(), "language": m.get("original_language"),
            "tmdb_genres": m.get("genre_ids") or [g["id"] for g in m.get("genres", [])],
            "released": released, "at_home": at_home, "poster": m.get("poster_path"),
            "backdrop": m.get("backdrop_path"), "overview": m.get("overview") or ""}

    def details(tmdb_id):
        m = tmdb(f"/movie/{tmdb_id}", append_to_response="release_dates,watch/providers")
        if m:
            save(m, m.get("imdb_id"), bool(m.get("release_date")) and is_at_home(m, today))
        else:
            films[str(tmdb_id)] = {"imdb": None, "checked": today.isoformat(), "language": None,
                                   "released": "", "at_home": True}

    def find(imdb_id):
        found = tmdb(f"/find/{imdb_id}", external_source="imdb_id").get("movie_results") or []
        ids[imdb_id] = (found[0]["id"] if found else None, today.isoformat())
        if found and str(found[0]["id"]) not in films:
            released = found[0].get("release_date") or ""
            save(found[0], imdb_id, bool(released) and is_old(released, today))

    left = 0
    found = pool.map(lambda p: discover(p, today), [p for p in playlists if p.get("find_on_tmdb")])
    left += run(pool, details, sorted({i for group in found for i in group if str(i) not in films}))
    known = {f["imdb"] for f in films.values()}
    for p in playlists:      # in order, so the first rows are complete first
        if not p.get("find_on_imdb"):
            continue
        need = [f for f in scored.values() if f["id"] not in known and f["id"] not in ids
                and passes_score(p, f) and passes_genre(p, f) and passes_dub(p, f)]
        left += run(pool, find, [f["id"] for f in sorted(need, key=lambda f: -f["votes"])])
    # recent films may have reached streaming since the last build
    recent = [k for k, f in films.items() if f["imdb"] in scored and not f["at_home"]
              and any(p.get("digital_only") and passes_score(p, scored[f["imdb"]]) and passes_language(p, f)
                      for p in playlists)]
    left += run(pool, details, recent)
    # renew the oldest saved details; until then the old ones stay in use
    cutoff = (today - timedelta(days=REFRESH_DAYS)).isoformat()
    old = sorted((f["checked"], k) for k, f in films.items() if f["checked"] < cutoff)
    run(pool, details, [k for _, k in old[:len(films) // REFRESH_SHARE + 1]])
    unknown = sorted((day, k) for k, (t, day) in ids.items() if t is None and day < cutoff)
    run(pool, find, [k for _, k in unknown[:len(ids) // REFRESH_SHARE + 1]])
    print(f"{len(films)} films known, {left} lookups left for the next build")
    return left


def select(p, films):
    chosen = [f for f in films if passes_score(p, f) and passes_genre(p, f) and passes_dub(p, f)
              and passes_language(p, f) and (f["at_home"] or not p.get("digital_only"))]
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


def write_site(config, results, today, memory, left):
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir()
    (OUT / MEMORY).write_bytes(gzip.compress(json.dumps(memory, separators=(",", ":")).encode("utf-8")))
    note = f"<p>{left} films still to look up; the next build continues.</p>" if left else ""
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
<h1>{html.escape(config['addon_name'])}</h1><p>Last updated {today:%d %B %Y}</p><ul>{rows}</ul>{note}
<p>Addon link for Nuvio:</p><p><a id="m" href="manifest.json">manifest.json</a></p>
<script>m.textContent=m.href</script>
<p><small>Information courtesy of IMDb (https://www.imdb.com). Used with permission.
This product uses the TMDB API but is not endorsed or certified by TMDB.</small></p>
""", encoding="utf-8")


def main():
    if not os.environ.get("TMDB_API_KEY", "").strip():
        sys.exit("TMDB_API_KEY is missing. Add it to the Cloudflare Pages project's variables.")
    today = date.today()
    config = json.loads(Path("playlists.json").read_text(encoding="utf-8"))
    playlists = config["playlists"]
    memory = load_memory(config)
    scored = load_scored_films(playlists)
    print(f"IMDb files read after {time.monotonic() - START:.0f} seconds")
    with ThreadPoolExecutor(WORKERS) as pool:
        left = look_up(memory, scored, today, pool, playlists)
    films = list({f["imdb"]: {**scored[f["imdb"]], **f} for f in memory["films"].values()
                  if f["imdb"] in scored and f["released"] and f["released"] <= today.isoformat()}.values())
    results = {p["id"]: select(p, films) for p in config["playlists"]}
    for p in config["playlists"]:
        print(f"{p['name']}: {len(results[p['id']])} films")
        if not results[p["id"]]:   # stop here, so yesterday's working list stays online
            sys.exit(f"'{p['name']}' came out empty, so nothing was published.")
    write_site(config, results, today, memory, left)
    print(f"Finished after {time.monotonic() - START:.0f} seconds")


if __name__ == "__main__":
    main()
