// Finds a series' episodes on YouTube. Used by the functions in functions/.
// Search goes through the same private service YouTube's own website uses, so it needs no key.
// Bump CACHE_VERSION after changing the matching rules, so saved answers are thrown away.
const CACHE_VERSION = 1;
const DAY = 86400;
const LANGUAGES = { pa: "punjabi", hi: "hindi" };
const MIN_SECONDS = 15 * 60;  // shorter videos are skipped
const MAX_STREAMS = 12;

// ---------- reading titles ----------

const BAR = "|";
const REJECT = /\b(trailers?|teasers?|promos?|promotion|reactions?|reacts?|reacting|reviews?|explained|explanation|explain|clips?|scenes?|behind the scenes|bts|making of|recap|highlights?|preview|bloopers?|shorts|announcement|interview|ost|lyrical|lyrics|full song|video song|title song|audio song|status|coming (?:soon|up)|radio play|podcast|gameplay|roast|spoof|parody)\b/;
const FULL_FILM = /\bfull (?:\w+ ){0,2}(?:movie|film)\b/;
const NOISE = new Set(("a an the new latest best superhit full hd uhd fhd 4k official video videos web series webseries webserie show tv serial " +
  "drama comedy punjabi hindi urdu indian pakistani haryanvi english subtitles subtitle subs sub eng esub with in and " +
  "movie film watch now online free exclusive original originals season episode finale last first part").split(" "));
const EP = "(?:episodes?|epi|eps?|epsd|ਐਪੀਸੋਡ|ਐਪੀਸੋਡ਼|एपिसोड|قسط)";
const PART = "(?:part|pt|bhag|chapter|भाग|ਭਾਗ)";
const GAP = "\\s*(?:no|number)?\\s*\\|?\\s*0*";
const START = "(?<![\\p{L}\\p{M}\\p{N}])";
const END = "(?![\\p{N}])";
const MONTH = "(?:jan|feb|mar|apr|may|jun|jul|aug|sep|sept|oct|nov|dec)[a-z]*";
const re = (s, flags = "u") => new RegExp(s, flags);
const PATTERNS = {
  range: re(`${START}${EP}${GAP}\\d{1,4}\\s*(?:-|–|to|&|and|,)\\s*(?:${EP}${GAP})?\\d{1,4}${END}`),
  epAfter: re(`${START}(\\d{1,4})(?:st|nd|rd|th)\\s+${EP}`),
  ep: re(`${START}${EP}${GAP}(\\d{1,4})${END}`),
  sE: re(`${START}s\\s*0*\\d{1,2}\\s*\\|?\\s*e\\s*0*(\\d{1,4})${END}`),
  e: re(`${START}e0*(\\d{1,4})${END}`),
  x: re(`${START}(\\d{1,2})x(\\d{2,3})${END}`),
  part: re(`${START}${PART}${GAP}(\\d{1,3})${END}`),
  seasonAfter: re(`${START}(\\d{1,2})(?:st|nd|rd|th)\\s+season`),
  season: re(`${START}(?:season|s)\\s*\\|?\\s*0*(\\d{1,2})${END}`),
};
const LONE = re(`${START}(\\d{1,3})${END}(?!\\s*(?:min|mins|minutes?|hours?|hrs?|k|m|million|lakh|crore|years?|days?|p|am|pm|st|nd|rd|th|x)(?![a-z]))(?![\\p{L}])`, "gu");

/** Lower case, no accents or apostrophes, and "|" wherever the title is divided into parts. */
export function plain(text) {
  return text.normalize("NFKD").replace(/[\u0300-\u036f]/g, "").normalize("NFC").toLowerCase()
    .replace(/[\u0966-\u096f]/g, c => c.charCodeAt(0) - 0x966)
    .replace(/[\u0a66-\u0a6f]/g, c => c.charCodeAt(0) - 0xa66)
    .replace(/['’‘`]/g, "").replace(/&/g, " and ")
    .replace(/\s[-–—~]+\s|[–—|•·:॥।/\\()\[\]{},!?"“”]+|(?<=\s)i(?=\s)(?=.*\si\s)/g, ` ${BAR} `)
    .replace(/[^\p{L}\p{M}\p{N}|]+/gu, " ").replace(/(?:\s*\|\s*)+/g, ` ${BAR} `).trim();
}

/** Spellings vary (Takht/Takhat, Kasooti/Kasuti), so compare a simplified form. */
const simple = w => w.replace(/oo/g, "u").replace(/ee/g, "i").replace(/(.)\1+/g, "$1");

function distance(a, b, max) {
  if (Math.abs(a.length - b.length) > max) return max + 1;
  let row = Array.from({ length: b.length + 1 }, (_, i) => i);
  for (let i = 1; i <= a.length; i++) {
    const next = [i];
    for (let j = 1; j <= b.length; j++)
      next[j] = Math.min(row[j] + 1, next[j - 1] + 1, row[j - 1] + (a[i - 1] !== b[j - 1]));
    row = next;
  }
  return row[b.length];
}

function sameWord(a, b) {
  if (a === b) return true;
  if (/\d/.test(a + b)) return false;
  const x = simple(a), y = simple(b), size = Math.min(x.length, y.length);
  const slack = size >= 8 ? 2 : size >= 5 ? 1 : 0;
  return x === y || (slack > 0 && x[0] === y[0] && distance(x, y, slack) <= slack);
}

/** Finds the series name in a title. Returns the title with the name replaced by "¤", or null. */
function takeName(title, name) {
  let words = plain(name).split(" ").filter(w => w && w !== BAR);
  if (words.length > 1 && words[0] === "the") words = words.slice(1);
  const tokens = title.split(" ");
  for (let start = 0; start < tokens.length; start++) {
    let at = start, n = 0;
    while (n < words.length && at < tokens.length) {
      if (n && tokens[at] === BAR) { at++; continue; }
      if (!sameWord(words[n], tokens[at])) break;
      n++; at++;
    }
    if (n === words.length) {
      if (tokens[start - 1] === "the") start--;
      return { rest: [...tokens.slice(0, start), "¤", ...tokens.slice(at)].join(" "), words };
    }
  }
  return null;
}

/** How well the name fits: 2 = stands alone, 1 = at one end of its part of the title, 0 = in the middle. */
function nameFit(rest) {
  const part = rest.split(BAR).find(p => p.includes("¤"));
  const bare = Object.values(PATTERNS).reduce((s, p) => s.replace(p, " "), part);
  const sides = bare.split("¤").map(side => side.split(" ").filter(w => w && !NOISE.has(w) && !/^\d+$/.test(w)));
  return 2 - Math.min(2, sides.filter(s => s.length).length);
}

/** Reads one title. Returns null unless it is an episode of the series. */
export function readTitle(rawTitle, names) {
  const title = plain(rawTitle);
  let best = null;
  for (const name of names) {
    const found = takeName(title, name);
    if (!found) continue;
    const { rest, words } = found, fit = nameFit(rest);
    if (fit === 0 && words.length < 3) continue;
    if (fit < 2 && words.length === 1) continue;      // one-word names turn up in all sorts of titles
    if (!best || fit > best.fit) best = { rest, fit, words: words.length };
  }
  if (!best || REJECT.test(best.rest)) return null;
  const { rest, fit, words } = best;
  // ranges such as "episode 1-5" are several episodes in one video
  const spaced = rawTitle.toLowerCase().replace(/[.#:]/g, " ");
  if (PATTERNS.range.test(spaced)) return null;

  const first = (...keys) => { for (const k of keys) { const m = rest.match(PATTERNS[k]); if (m) return +m.at(-1); } return null; };
  let season = first("seasonAfter", "season"), episode = first("epAfter", "sE", "ep", "e", "x"), sure = true, part = null;
  if (season === null && PATTERNS.x.test(rest)) season = +rest.match(PATTERNS.x)[1];
  if (episode !== null) {
    part = first("part");
    if (season === null) {      // "Name 2 Episode 3": the number after the name is the season
      const m = rest.match(/¤ (\d{1,2})(?= |$)/);
      if (m) season = +m[1];
    }
  } else {
    if (FULL_FILM.test(rest)) return null;
    episode = first("part");
    if (episode === null) {     // no word such as "episode": use the only number that is left
      const left = rest.replace(PATTERNS.season, " ").replace(PATTERNS.seasonAfter, " ")
        .replace(re(`\\d{1,2}(?:st|nd|rd|th)? ${MONTH}|${MONTH} \\d{1,2}(?!\\d)`, "gu"), " ");
      const numbers = [...left.matchAll(LONE)].map(m => +m[1]);
      if (numbers.length !== 1 || fit < 2) return null;
      episode = numbers[0];
      sure = false;
    }
  }
  if (!episode) return null;
  const years = [...rest.matchAll(/(?<!\d)(?:19|20)\d\d(?!\d)/g)].map(m => +m[0]);
  return { season, episode, part, sure, fit, words, years };
}

export function seconds(text) {
  return text ? text.split(":").reduce((total, n) => total * 60 + +n, 0) : 0;
}

/** Picks and ranks the videos for one episode. */
export function rank(videos, show, season, episode) {
  const sizes = show.seasons || {};
  // some uploaders keep counting through all the seasons
  const running = season > 1 && sizes[1]
    ? episode + Object.entries(sizes).reduce((n, [s, size]) => n + (+s > 0 && +s < season ? size : 0), 0) : null;
  const matches = [];
  for (const video of videos) {
    const length = seconds(video.length);
    if (length < MIN_SECONDS) continue;
    const t = readTitle(video.title, show.names);
    if (!t) continue;
    if (t.season !== null ? t.season !== season || t.episode !== episode
      : t.episode !== (season === 1 ? episode : running)) continue;
    if (/ - Topic$/.test(video.channel)) continue;      // music albums
    const language = LANGUAGES[show.language];
    const inLanguage = language && plain(`${video.title} ${video.channel}`).includes(language);
    if (language && !inLanguage && t.fit < 2 && t.words < 3) continue;   // short names also turn up in unrelated videos
    const runtime = show.runtime;
    if (runtime && runtime <= 75 && length < runtime * 60 * 0.35) continue;
    let score = t.fit * 15 + (t.sure ? 20 : 0) + (t.season !== null ? 8 : 0) - (t.part ? 12 : 0);
    if (runtime && Math.abs(length / 60 - runtime) <= Math.max(6, runtime * 0.25)) score += 10;
    if (t.years.length && show.year && Math.max(...t.years) < show.year - 1) score -= 25;
    if (inLanguage) score += 8;
    if (video.verified) score += 6;
    score += Math.min(8, Math.log10(video.views + 1));
    matches.push({ ...video, score, seconds: length });
  }
  if (matches.length > 2) {     // a much shorter copy than the others is usually cut
    const middle = matches.map(m => m.seconds).sort((a, b) => a - b)[matches.length >> 1];
    for (const m of matches) if (m.seconds < middle * 0.75) m.score -= 15;
  }
  return matches.sort((a, b) => b.score - a.score).slice(0, MAX_STREAMS);
}

export function toStream(video) {
  return {
    name: "YouTube",
    title: `${video.title}\n⏱ ${video.length}  👤 ${video.channel}${video.verified ? " ✓" : ""}  👁 ${video.views.toLocaleString("en-GB")}`,
    ytId: video.id,
    behaviorHints: { bingeGroup: `youtube-${plain(video.channel)}` },   // next episode from the same channel
  };
}

/** Episode numbers of a series that has no episode list anywhere else. */
export function episodeList(videos, show) {
  const seasons = {};
  for (const [s, size] of Object.entries(show.seasons || {})) if (+s > 0 && size) seasons[s] = { last: size, seen: {} };
  const known = Object.keys(seasons).length > 0;
  const numbers = [];
  for (const video of videos) {
    const t = seconds(video.length) >= MIN_SECONDS && readTitle(video.title, show.names);
    if (!t || !t.sure || t.fit < 1 || t.episode > 1500) continue;
    if (t.years.length && show.year && Math.max(...t.years) < show.year - 1) continue;
    numbers.push([t.season ?? 1, t.episode, video]);
  }
  for (const [s, e, video] of numbers) {
    if (known && !seasons[s]) continue;
    const season = seasons[s] ??= { last: 0, seen: {} };
    season.last = Math.max(season.last, e);
    season.seen[e] ??= video;
  }
  return Object.entries(seasons).flatMap(([s, { last, seen }]) => Array.from({ length: last }, (_, i) => ({
    id: `${show.id}:${s}:${i + 1}`, season: +s, episode: i + 1, title: `Episode ${i + 1}`,
    ...(show.released && { released: `${show.released}T00:00:00.000Z` }),
    ...(seen[i + 1] && { thumbnail: `https://i.ytimg.com/vi/${seen[i + 1].id}/hqdefault.jpg` }),
  })));
}

// ---------- fetching ----------

const RESULT = "contents.twoColumnSearchResultsRenderer.primaryContents.sectionListRenderer.contents.itemSectionRenderer.contents.videoRenderer.";
const FIELDS = ["videoId", "title.runs.text", "lengthText.simpleText", "ownerText.runs.text", "viewCountText.simpleText",
  "ownerBadges.metadataBadgeRenderer.style"].map(f => RESULT + f).join(",");     // 7 KB instead of 600 KB

export async function search(query) {
  const res = await fetch("https://www.youtube.com/youtubei/v1/search?prettyPrint=false", {
    method: "POST",
    headers: { "content-type": "application/json", "x-goog-fieldmask": FIELDS },
    body: JSON.stringify({
      context: { client: { clientName: "WEB", clientVersion: "2.20261201.00.00", hl: "en", gl: "GB" } },
      query, params: "EgIQAQ==",       // videos only
    }),
    signal: AbortSignal.timeout(8000),
  });
  if (!res.ok) throw new Error(`YouTube search: HTTP ${res.status}`);
  const sections = (await res.json()).contents?.twoColumnSearchResultsRenderer?.primaryContents?.sectionListRenderer?.contents || [];
  return sections.flatMap(s => s.itemSectionRenderer?.contents || []).map(c => c.videoRenderer).filter(v => v?.videoId && v.lengthText)
    .map(v => ({
      id: v.videoId, title: (v.title?.runs || []).map(r => r.text).join(""), length: v.lengthText.simpleText || "",
      channel: v.ownerText?.runs?.[0]?.text || "", views: +(v.viewCountText?.simpleText || "").replace(/\D/g, "") || 0,
      verified: (v.ownerBadges || []).some(b => /VERIFIED/.test(b.metadataBadgeRenderer?.style)),
    }));
}

/** Runs several searches at once. Fails only if all of them do. */
export async function searchAll(queries) {
  const results = await Promise.allSettled([...new Set(queries)].map(search));
  const good = results.filter(r => r.status === "fulfilled");
  if (!good.length) throw results[0].reason;
  return { complete: good.length === results.length,
    videos: [...new Map(good.flatMap(r => r.value).map(v => [v.id, v])).values()] };
}

/** Name, year, language and season sizes: from this addon's own list, then from Cinemeta for other series. */
export async function loadShow(id, request, env) {
  const own = await env.ASSETS.fetch(new URL("/series.json", request.url)).then(r => r.ok ? r.json() : {}).catch(() => ({}));
  const mine = own[id], show = { id, names: [...(mine?.names || [])], year: mine?.year, language: mine?.language,
    seasons: mine?.seasons, meta: mine?.meta, released: mine?.released };
  const res = await fetch(`https://v3-cinemeta.strem.io/meta/series/${id}.json`, { signal: AbortSignal.timeout(6000) }).catch(() => null);
  const other = res?.ok ? (await res.json().catch(() => ({}))).meta : null;
  if (other?.name) {
    show.names.push(other.name);
    show.year ??= parseInt(other.releaseInfo || other.year) || undefined;
    show.runtime = /^\d+ min/.test(other.runtime || "") ? parseInt(other.runtime) : undefined;
    if (!Object.keys(show.seasons || {}).length && other.videos?.length) {
      show.seasons = {};
      for (const v of other.videos) if (v.season > 0) show.seasons[v.season] = (show.seasons[v.season] || 0) + 1;
    }
  }
  show.names = [...new Map(show.names.filter(Boolean).map(n => [plain(n), n])).values()];
  return show;
}

export function queries(show, season, episode) {
  const [name] = show.names, language = LANGUAGES[show.language] || "";
  if (!episode) return [`${name} ${language} episode`, `${name} episode 1`, `${name} last episode`, name];
  const list = [season > 1 ? `${name} season ${season} episode ${episode}` : `${name} episode ${episode}`,
    `${name} ${language} web series`.replace(/\s+/g, " ")];
  if (season === 1) list.push(`${name} ep ${episode} ${language}`.trim());
  if (show.names[1]) list.push(`${show.names[1]} ${season > 1 ? `season ${season} ` : ""}episode ${episode}`);
  return list;
}

// ---------- answering ----------

export function reply(data, { status = 200, keep = 3600 } = {}) {
  return new Response(JSON.stringify(data), { status, headers: {
    "content-type": "application/json; charset=utf-8", "access-control-allow-origin": "*",
    "cache-control": keep ? `public, max-age=${keep}` : "no-store" } });
}

/** Answers from the saved copy, or works it out and saves it: a week if something was found, a day if not. */
export async function saved(context, key, work) {
  const { request } = context, cache = caches.default;
  const url = new URL(`/_saved/${CACHE_VERSION}/${key}`, request.url).href;
  const hit = await cache.match(url).catch(() => null);
  if (hit) {
    const { data, status } = await hit.json();
    const res = reply(data, { status });
    res.headers.set("x-saved", "yes");
    return res;
  }
  let result;
  try {
    result = await work();
  } catch (e) {        // never save a failure
    console.error(`${key}: ${e.message}`);
    const res = reply({ streams: [], meta: null }, { status: key.startsWith("meta") ? 503 : 200, keep: 0 });
    res.headers.set("x-problem", String(e.message).replace(/[^\x20-\x7e]/g, " ").slice(0, 150));
    return res;
  }
  const { data, status = 200, found, complete = true } = result;
  if (complete) {
    const copy = new Response(JSON.stringify({ data, status }), { headers: { "cache-control": `public, max-age=${found ? 7 * DAY : DAY}` } });
    context.waitUntil(cache.put(url, copy).catch(e => console.error(`not saved: ${e.message}`)));
  }
  return reply(data, { status, keep: complete ? 3600 : 0 });
}
