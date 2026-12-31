import { loadShow, queries, rank, reply, saved, searchAll, toStream } from "../../../youtube.js";

// /stream/series/tt1234567:1:6.json
export async function onRequestGet(context) {
  const m = decodeURIComponent(context.params.id).match(/^(tt\d{5,10}):(\d{1,3}):(\d{1,4})\.json$/);
  if (!m || +m[2] < 1) return reply({ streams: [] });
  const [id, season, episode] = [m[1], +m[2], +m[3]];
  return saved(context, `stream/${id}/${season}/${episode}`, async () => {
    const show = await loadShow(id, context.request, context.env);
    if (!show.names.length) return { data: { streams: [] }, found: false };
    const { videos, complete } = await searchAll(queries(show, season, episode));
    const streams = rank(videos, show, season, episode).map(toStream);
    return { data: { streams }, found: streams.length > 0, complete };
  });
}
