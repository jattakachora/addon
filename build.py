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
import random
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
KINDS = {"movie": "movie", "tvMovie": "movie", "tvSeries": "series", "tvMiniSeries": "series"}
SCI_FI_AND_FANTASY = 10765  # TMDB has one shared genre for series, so keywords tell them apart
SCI_FI_WORDS = re.compile(r"science fiction|sci-?fi|\bspace|alien|dystopia|future|futuristic|time (travel|loop|machine)"
                          r"|robot|android|artificial intelligence|\bai\b|superhero|super ?power|apocalyp|parallel (universe|world)"
                          r"|alternate (universe|reality|history|timeline)|multiverse|cyber|virtual reality|simulation|mutant|clon(e|ing)"
                          r"|experiment|technolog|planet|galaxy|star wars|star trek|genetic|extraterrestrial|\bufo|telekinesis|mecha", re.I)
FANTASY_WORDS = re.compile(r"magic|dragon|witch|wizard|vampire|werewol|demon|ghost|fairy|faerie|kingdom|sword|myth|sorcer"
                           r"|high fantasy|dark fantasy|\bgods?\b|angel|devil|\belf|elves|prophecy|afterlife|supernatural|occult", re.I)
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
    if film["rating"] is None:
        return p.get("allow_unrated", False)
    return film["rating"] > p.get("rating_above", 0) and film["votes"] >= p.get("min_votes", 0)


def is_sci_fi_series(imdb_genres, tmdb_genres, keywords):
    if "Sci-Fi" in imdb_genres:
        return True
    if SCI_FI_AND_FANTASY not in tmdb_genres:
        return False
    sci_fi = sum(bool(SCI_FI_WORDS.search(k)) for k in keywords)
    fantasy = sum(bool(FANTASY_WORDS.search(k)) for k in keywords)
    if not sci_fi and not fantasy:
        return "Fantasy" not in imdb_genres
    return sci_fi > fantasy or (sci_fi == fantasy and "Fantasy" not in imdb_genres)


def passes_genre(p, film):
    """IMDb's file lists only three genres per film, so TMDB's genres count too."""
    if "sci_fi" in p:      # series; before TMDB is asked, "keywords" is missing and only IMDb's genres count
        if "keywords" not in film:
            return p["sci_fi"] == ("Sci-Fi" in film["genres"])
        return p["sci_fi"] == is_sci_fi_series(film["genres"], film["tmdb_genres"], film["keywords"])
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


def kind_of(p):
    return p.get("type", "movie")


def passes_language(p, film):
    if film.get("id") in p.get("include", []):   # added by hand, because TMDB has the wrong language
        return True
    language = film["language"]
    return ((not p.get("original_languages") or language in p["original_languages"])
            and language not in p.get("not_languages", []))


def passes_language_score(p, film):
    """Extra score rule for one language, for example English above 6 while Hindi can have any score."""
    rule = p.get("score_by_language", {}).get(film["language"])
    return not rule or passes_score(rule, film)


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


def plain_name(name):
    return re.sub(r"\W", "", name.lower())


def load_scored_films(playlists, series_names):
    """Every film on IMDb that meets at least one playlist's score and vote rules, or is added by hand.

    Also fills series_names with {name: [(id, year)]}, to link TMDB series that lack an IMDb id.
    """
    added = {i for p in playlists for i in p.get("include", [])}
    scores = {}
    for r in imdb_rows("title.ratings.tsv.gz"):
        film = {"rating": float(r["averageRating"]), "votes": int(r["numVotes"])}
        if any(passes_score(p, film) for p in playlists):
            scores[r["tconst"]] = film
    hindi = load_hindi_titles() if any(p.get("hindi_dub") for p in playlists) else {}
    films, shared = {}, {}
    kinds = {kind_of(p) for p in playlists}
    for r in imdb_rows("title.basics.tsv.gz"):
        i = r["tconst"]
        kind = KINDS.get(r["titleType"])
        if kind == "series" and r["startYear"].isdigit():
            series_names.setdefault(plain_name(r["primaryTitle"]), []).append((i, int(r["startYear"])))
        if i in added and i not in scores:
            scores[i] = {"rating": None, "votes": 0}
        if i not in scores or kind not in kinds or r["isAdult"] == "1":
            continue
        genres = shared.setdefault(r["genres"], [] if r["genres"] == "\\N" else r["genres"].split(","))
        films[i] = {**scores[i], "id": i, "kind": kind, "name": r["primaryTitle"], "genres": genres,
                    "year": r["startYear"],
                    "hindi": hindi_evidence(hindi.get(i, []), (r["primaryTitle"], r["originalTitle"]),
                                            scores[i]["votes"])}
    return films


def load_memory(config):
    """What earlier builds learnt. Stops the build if it can't be read, so films don't vanish for a day."""
    empty = {}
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
        path, day = ("/discover/tv", "first_air_date") if kind_of(p) == "series" else \
                    ("/discover/movie", "primary_release_date")
        votes = p.get("tmdb_min_votes", max(10, p.get("min_votes", 0) // 400))
        query = {"vote_count.gte": votes.get(language, 0) if isinstance(votes, dict) else votes,
                 f"{day}.lte": today.isoformat(), "sort_by": f"{day}.desc"}
        if p.get("released_from"):
            query[f"{day}.gte"] = p["released_from"]
        if p.get("tmdb_genres"):
            query["with_genres"] = "|".join(map(str, p["tmdb_genres"]))
        if language:
            query["with_original_language"] = language
        page = pages = 1
        while page <= pages:
            data = tmdb(path, page=page, **query)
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


def cinema_date(m, today):
    """When a film reached cinemas: the latest of its UK, Indian and US openings so far, else the first elsewhere."""
    opened = {}
    for country in m.get("release_dates", {}).get("results", []):
        for kind in (3, 2):       # normal cinema release, else a limited one
            dates = [d["release_date"][:10] for d in country["release_dates"] if d["type"] == kind]
            if dates:
                if min(dates) <= today.isoformat():
                    opened[country.get("iso_3166_1")] = min(dates)
                break
    main = [opened[c] for c in ("GB", "IN", "US") if c in opened]
    return max(main) if main else min(opened.values(), default="")


def latest_season(m, today):
    """First air date of the newest season that has started, leaving out specials (season 0)."""
    dates = [x["air_date"] for x in m.get("seasons") or []
             if x.get("season_number") and x.get("air_date") and x["air_date"] <= today.isoformat()]
    return max(dates, default="")


def look_up(memory, scored, today, pool, playlists, kind, series_names):
    """Fill the memory with TMDB's details for every film (or series) a playlist might need."""
    series = kind == "series"
    films = memory.setdefault("series" if series else "films", {})
    ids = memory.setdefault("series_ids" if series else "ids", {})
    playlists = [p for p in playlists if kind_of(p) == kind]
    def save(m, imdb_id, at_home):
        released = m.get("first_air_date" if series else "release_date") or ""
        films[str(m["id"])] = {
            "imdb": imdb_id, "checked": today.isoformat(), "language": m.get("original_language"),
            "tmdb_genres": m.get("genre_ids") or [g["id"] for g in m.get("genres", [])],
            "released": released, "at_home": at_home, "poster": m.get("poster_path"),
            "backdrop": m.get("backdrop_path"), "overview": m.get("overview") or ""}
        if not series and not at_home:     # may be in cinemas now
            films[str(m["id"])].update(name=m.get("title") or "", cinema=cinema_date(m, today))
        if series:
            films[str(m["id"])]["name"] = m.get("name") or ""
            if "seasons" in m:
                films[str(m["id"])]["latest_season"] = latest_season(m, today)
                films[str(m["id"])]["season_sizes"] = {str(x["season_number"]): x.get("episode_count") or 0
                                                       for x in m["seasons"] if x.get("season_number")}
                films[str(m["id"])]["original"] = m.get("original_name") or ""
            films[str(m["id"])]["keywords"] = [k["name"] for k in m.get("keywords", {}).get("results", [])]

    def details(tmdb_id):
        if series:
            m = tmdb(f"/tv/{tmdb_id}", append_to_response="external_ids,keywords")
            if m:
                return save(m, m.get("external_ids", {}).get("imdb_id"), True)
            films[str(tmdb_id)] = {"imdb": None, "checked": today.isoformat(), "language": None,
                                   "released": "", "at_home": True}
            return None
        m = tmdb(f"/movie/{tmdb_id}", append_to_response="release_dates,watch/providers")
        if m:
            save(m, m.get("imdb_id"), bool(m.get("release_date")) and is_at_home(m, today))
        else:
            films[str(tmdb_id)] = {"imdb": None, "checked": today.isoformat(), "language": None,
                                   "released": "", "at_home": True}

    def find(imdb_id):
        found = tmdb(f"/find/{imdb_id}", external_source="imdb_id").get("tv_results" if series else "movie_results") or []
        ids[imdb_id] = (found[0]["id"] if found else None, today.isoformat())
        if series and found and SCI_FI_AND_FANTASY in found[0].get("genre_ids", []):
            details(found[0]["id"])
        elif series and found:
            save(found[0], imdb_id, True)
        elif found and str(found[0]["id"]) not in films:
            released = found[0].get("release_date") or ""
            save(found[0], imdb_id, bool(released) and is_old(released, today))

    left = 0
    found = pool.map(lambda p: discover(p, today), [p for p in playlists if p.get("find_on_tmdb")])
    left += run(pool, details, sorted({i for group in found for i in group if str(i) not in films}))
    if any(p.get("allow_unrated") and not p.get("cinema_from") for p in playlists):   # details saved before names were kept
        left += run(pool, details, [k for k, f in films.items() if f["released"] and not f.get("name")
                                    and any(p.get("allow_unrated") and not p.get("cinema_from")
                                            and passes_language(p, f) for p in playlists)])
    known = {f["imdb"] for f in films.values()}
    run(pool, find, [i for p in playlists for i in p.get("include", [])
                     if i in scored and i not in known and i not in ids])
    for p in playlists:      # in order, so the first rows are complete first
        if not p.get("find_on_imdb"):
            continue
        need = [f for f in scored.values() if f["kind"] == kind and f["id"] not in known and f["id"] not in ids
                and passes_score(p, f) and passes_genre(p, f) and passes_dub(p, f)
                and (not p.get("released_from") or f["year"] >= str(int(p["released_from"][:4]) - 1))]
        left += run(pool, find, [f["id"] for f in sorted(need, key=lambda f: -f["votes"])])
    # recent films may have reached streaming since the last build
    def worth_checking(p, f):
        if p.get("cinema_from"):
            scores = scored.get(f["imdb"], {"rating": None, "votes": 0})
            return f["released"] >= p["released_from"] and passes_language(p, f) and \
                passes_language_score(p, {**f, "rating": scores["rating"], "votes": scores["votes"]})
        return p.get("digital_only") and f["imdb"] in scored and passes_score(p, scored[f["imdb"]]) \
            and passes_language(p, f)
    recent = [k for k, f in films.items() if not f["at_home"] and any(worth_checking(p, f) for p in playlists)]
    left += run(pool, details, recent)
    if series:      # every series on show, every day, so a new season moves it up
        shown = {f["tmdb"] for f in join(memory, scored, series_names, playlists, today, ("series",))
                 if "tmdb" in f and any(select(p, [f]) for p in playlists)}
        left += run(pool, details, [k for k in sorted(shown) if films[k]["checked"] < today.isoformat()
                                    or "season_sizes" not in films[k]])
    # renew the oldest saved details; until then the old ones stay in use
    cutoff = (today - timedelta(days=REFRESH_DAYS)).isoformat()
    old = sorted((f["checked"], k) for k, f in films.items() if f["checked"] < cutoff)
    run(pool, details, [k for _, k in old[:len(films) // REFRESH_SHARE + 1]])
    unknown = sorted((day, k) for k, (t, day) in ids.items() if t is None and day < cutoff)
    run(pool, find, [k for _, k in unknown[:len(ids) // REFRESH_SHARE + 1]])
    print(f"{len(films)} {'series' if series else 'films'} known, {left} lookups left for the next build")
    return left


def join(memory, scored, series_names, playlists, today, kinds=("movie", "series")):
    """IMDb's scores and TMDB's details together, one entry per film or series."""
    joined = {}
    for kind, group in (("movie", "films"), ("series", "series")):
        if kind not in kinds:
            continue
        unrated = [p for p in playlists if kind_of(p) == kind and p.get("allow_unrated")]
        for k, f in memory[group].items():
            f = {**f, "tmdb": k}
            if not f["released"] or f["released"] > today.isoformat():
                continue
            i, wanted = f["imdb"], any(passes_language(p, f) for p in unrated)
            if not i and wanted and kind == "series":
                year = int(f["released"][:4])
                same = [n for n, y in series_names.get(plain_name(f.get("name") or ""), []) if abs(y - year) <= 1]
                i = same[0] if len(same) == 1 else None
            if i in scored and scored[i]["kind"] == kind:
                joined[i] = {**scored[i], **f, "name": scored[i]["name"], "tmdb_name": f.get("name")}
            elif i and wanted and i not in joined and f.get("name"):
                joined[i] = {"id": i, "kind": kind, "genres": [], "rating": None, "votes": 0, "hindi": "", **f}
    for p in playlists:
        for i in p.get("include", []) if kind_of(p) in kinds else []:    # added by hand, but unknown to TMDB
            if i in scored and i not in joined and scored[i]["year"].isdigit():
                joined[i] = {**scored[i], "released": scored[i]["year"] + "-01-01", "language": None, "at_home": True,
                             "tmdb_genres": [], "keywords": [], "poster": None, "backdrop": None, "overview": ""}
    return list(joined.values())


def select(p, films):
    chosen = [f for f in films if f["kind"] == kind_of(p) and f["released"] >= p.get("released_from", "")
              and passes_score(p, f) and passes_genre(p, f) and passes_dub(p, f)
              and passes_language(p, f) and (f["at_home"] or not p.get("digital_only"))
              and passes_language_score(p, f)
              and (not p.get("cinema_from") or not f["at_home"] and f.get("cinema", "") >= p["cinema_from"])]
    keys = {"newest": lambda f: (f["released"], f["votes"]),
            "latest_season": lambda f: (f.get("latest_season") or f["released"], f["votes"]),
            "cinema": lambda f: (f.get("cinema", ""), f["votes"]),
            "rating": lambda f: (f["rating"], f["votes"]),
            "votes": lambda f: f["votes"]}
    return sorted(chosen, key=keys[p.get("sort", "newest")], reverse=True)


def surprise(p, results, today):
    """A daily mix from other rows. Each row's good films form a fixed shuffled ring, and every
    day takes the next few, so nothing comes back until the whole ring has been shown."""
    picked = {}
    for source in p["mix"]:
        ring = [f for f in results[source["from"]] if f["at_home"] and f["rating"] is not None
                and f["rating"] >= source["rating_from"] and f["votes"] >= source["min_votes"]]
        ring.sort(key=lambda f: random.Random(f["id"]).random())
        start, taken = today.toordinal() * source["count"], 0
        for n in range(len(ring)):
            f = ring[(start + n) % len(ring)]
            if taken == source["count"]:
                break
            if f["id"] not in picked:
                picked[f["id"]] = f
                taken += 1
    films = list(picked.values())
    random.Random(today.toordinal()).shuffle(films)
    return films


def to_meta(f):
    meta = {"id": f["id"], "type": f["kind"], "name": f["name"], "posterShape": "poster",
            "releaseInfo": f["released"][:4],
            "genres": f["genres"], "description": f["overview"]}
    latest = (f.get("latest_season") or "")[:4]
    if latest > f["released"][:4]:
        meta["releaseInfo"] += f"\u2013{latest}"      # for example 2016-2025, first and latest season
    if f["rating"] is not None:
        meta["imdbRating"] = f"{f['rating']:.1f}"
    if not f["poster"]:
        meta["poster"] = f"https://images.metahub.space/poster/medium/{f['id']}/img"
    if f["poster"]:
        meta["poster"] = IMG + "w500" + f["poster"]
    if f["backdrop"]:
        meta["background"] = IMG + "w1280" + f["backdrop"]
    return meta


def lacks_episodes(f):
    """True if Cinemeta, the usual source of episode lists, has none for this series."""
    req = urllib.request.Request(f"https://v3-cinemeta.strem.io/meta/series/{f['id']}.json",
                                 headers={"User-Agent": "nuvio-playlists"})
    try:
        with urllib.request.urlopen(req, timeout=20) as r:
            return not (json.loads(r.read()).get("meta") or {}).get("videos")
    except urllib.error.HTTPError as e:
        return e.code == 404
    except (OSError, http.client.HTTPException, ValueError):
        return False


def series_list(config, results, pool):
    """What the YouTube search (youtube.js) needs to know about every series in the rows."""
    shown = {f["id"]: f for p in config["playlists"] if kind_of(p) == "series" for f in results[p["id"]]}
    local_language = [f for f in shown.values() if f["language"] != "en"]
    missing = {f["id"] for f, gone in zip(local_language, pool.map(lacks_episodes, local_language)) if gone}
    listed = {}
    for i, f in shown.items():
        names = list(dict.fromkeys(filter(None, (f["name"], f.get("tmdb_name"), f.get("original")))))
        listed[i] = {"names": names, "year": int(f["released"][:4]), "language": f["language"],
                     "seasons": f.get("season_sizes", {})}
        if i in missing:
            listed[i].update(meta=to_meta(f), released=f["released"])
    print(f"{len(listed)} series can be searched on YouTube, {len(missing)} get their episode list from it")
    return listed


def write_json(path, data):
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, ensure_ascii=False, separators=(",", ":")), encoding="utf-8")


def write_site(config, results, today, memory, left, series):
    shutil.rmtree(OUT, ignore_errors=True)
    OUT.mkdir()
    (OUT / MEMORY).write_bytes(gzip.compress(json.dumps(memory, separators=(",", ":")).encode("utf-8")))
    note = f"<p>{left} titles still to look up; the next build continues.</p>" if left else ""
    write_json(OUT / "series.json", series)
    resources = ["catalog", {"name": "stream", "types": ["series"], "idPrefixes": ["tt"]}]
    no_episodes = sorted(i for i, s in series.items() if "meta" in s)
    if no_episodes:       # whole ids, so other series keep the details of the user's own metadata addon
        resources.append({"name": "meta", "types": ["series"], "idPrefixes": no_episodes})
    write_json(OUT / "manifest.json", {
        "id": "community.my-nuvio-playlists",
        "version": f"2.{today:%Y%m%d}.0",
        "name": config["addon_name"],
        "description": "Personal playlists by IMDb score, rebuilt daily. Finds series episodes on YouTube.",
        "resources": resources, "types": ["movie", "series"], "idPrefixes": ["tt"],
        "catalogs": [{"type": kind_of(p), "id": p["id"], "name": p["name"],
                      "extra": [{"name": "skip", "isRequired": False}]} for p in config["playlists"]]})
    for p in config["playlists"]:
        metas = [to_meta(f) for f in results[p["id"]]]
        base = OUT / "catalog" / kind_of(p)
        write_json(base / f"{p['id']}.json", {"metas": metas[:PAGE]})
        for skip in range(0, len(metas), PAGE):
            write_json(base / p["id"] / f"skip={skip}.json", {"metas": metas[skip:skip + PAGE]})
        write_json(base / p["id"] / f"skip={len(metas)}.json", {"metas": []})  # end of list
    rows = "".join(f"<li>{html.escape(p['name'])}: {len(results[p['id']])} {'series' if kind_of(p) == 'series' else 'films'}</li>"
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
    playlists = [p for p in config["playlists"] if "mix" not in p]
    for p in playlists:
        if p.get("in_cinemas_days"):      # "released_from" allows for festival premieres long before the opening
            p["cinema_from"] = (today - timedelta(days=p["in_cinemas_days"])).isoformat()
            p["released_from"] = (today - timedelta(days=365)).isoformat()
    memory = load_memory(config)
    series_names = {}
    scored = load_scored_films(playlists, series_names)
    print(f"IMDb files read after {time.monotonic() - START:.0f} seconds")
    with ThreadPoolExecutor(WORKERS) as pool:
        left = sum(look_up(memory, scored, today, pool, playlists, kind, series_names) for kind in ("movie", "series"))
    films = join(memory, scored, series_names, playlists, today)
    results = {p["id"]: select(p, films) for p in playlists}
    results.update({p["id"]: surprise(p, results, today) for p in config["playlists"] if "mix" in p})
    for p in config["playlists"]:
        print(f"{p['name']}: {len(results[p['id']])} films")
        if not results[p["id"]] and not p.get("may_be_empty"):   # stop here, so yesterday's working list stays online
            sys.exit(f"'{p['name']}' came out empty, so nothing was published.")
    with ThreadPoolExecutor(WORKERS) as pool:
        series = series_list(config, results, pool)
    write_site(config, results, today, memory, left, series)
    print(f"Finished after {time.monotonic() - START:.0f} seconds")


if __name__ == "__main__":
    main()
