# Nuvio playlists

A film catalogue addon for Nuvio and Stremio, built from IMDb scores and TMDB details.

Addon link: `https://addon-aj2.pages.dev/manifest.json`

- `playlists.json`: the playlist rules. The addon rebuilds after each edit.
- `build.py`: builds the addon. Cloudflare Pages runs it (output folder `site`, needs `TMDB_API_KEY`).
- `timer/`: a Cloudflare Worker that starts a new build every day (needs the `DEPLOY_HOOK` secret).
- `memory.json.gz` (published with the site): TMDB details from earlier builds, so each build only looks up new films. If a build runs out of time, the next one continues.

"Hindi dubbed" rows go by the Hindi titles IMDb lists. No free source confirms the audio track.

Series rows use `"type": "series"`. `sci_fi` decides which side a show falls on, because TMDB has one shared genre for sci-fi and fantasy series.

A row with `"mix"` (Surprise Me) picks a few films from other rows each day, without repeats until each pool has been used up.

## Series episodes from YouTube

Opening an episode searches YouTube for it (no key needed) and offers every upload that matches, best first. Nuvio plays them itself.

- `youtube.js`: the search, the title matching and the ranking. Videos under 15 minutes are skipped (`MIN_SECONDS`).
- `functions/`: the two addresses Nuvio calls, run by Cloudflare Pages: `stream` for videos, and `meta` for series that have no episode list elsewhere.
- `series.json` (published with the site): names, languages and season sizes of the series in the rows.
- Answers are saved for a week, or for a day if nothing was found. Raise `CACHE_VERSION` after changing the rules.
- Tests: `node --test tests/*.mjs`
