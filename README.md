# Nuvio playlists

A film catalogue addon for Nuvio and Stremio, built from IMDb scores and TMDB details.

Addon link: `https://addon-aj2.pages.dev/manifest.json`

- `playlists.json`: the playlist rules. The addon rebuilds after each edit.
- `build.py`: builds the addon. Cloudflare Pages runs it (output folder `site`, needs `TMDB_API_KEY`).
- `timer/`: a Cloudflare Worker that starts a new build every day (needs the `DEPLOY_HOOK` secret).
