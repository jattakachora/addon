import { episodeList, loadShow, queries, reply, saved, searchAll } from "../../../youtube.js";

// Only for series that have no episode list elsewhere. build.py names them in the manifest.
export async function onRequestGet(context) {
  const m = decodeURIComponent(context.params.id).match(/^(tt\d{5,10})\.json$/);
  if (!m) return reply({ meta: null }, { status: 404 });
  return saved(context, `meta/${m[1]}`, async () => {
    const show = await loadShow(m[1], context.request, context.env);
    if (!show.meta) return { data: { meta: null }, status: 404, found: false };
    const { videos: found, complete } = await searchAll(queries(show));
    const videos = episodeList(found, show);
    return videos.length ? { data: { meta: { ...show.meta, videos } }, found: true, complete }
      : { data: { meta: null }, status: 404, found: false, complete };
  });
}
