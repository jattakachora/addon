// Run with: node --test tests/
import test from "node:test";
import assert from "node:assert/strict";
import { episodeList, rank, readTitle } from "../youtube.js";

const read = (title, ...names) => { const t = readTitle(title, names); return t && [t.season, t.episode]; };
const cases = [
  ["EPISODE 6 | THE TAKHT INC | PUNJABI WEB-SERIES", "The Takht Inc", [null, 6]],
  ["EPISODE 1 | THE TAKHAT INC | PUNJABI WEB-SERIES", "The Takht Inc", [null, 1]],
  ["The Takht Inc | Episode 6 - The Final Throne | Hindi Web Series Finale @Thetakhtinc.", "The Takht Inc", [null, 6]],
  ["The Takht Inc (2/10) CLIP - Web Series | Takht", "The Takht Inc", null],
  ["Ishq-o-Takht Episode 6 | Alauddin Faces a New Threat", "The Takht Inc", null],
  ["Yaar Jigree Kasooti Degree Season 2 | Episode 3 - REMAND | Latest Punjabi Web Series 2020", "Yaar Jigree Kasooti Degree", [2, 3]],
  ["Yaar Jigree Kasuti Degree | Episode 11 - Retaliation | Punjabi Web Series 2018", "Yaar Jigree Kasooti Degree", [null, 11]],
  ["Yaar Jigree Kasooti Degree 3 | Full Punjabi Movie | New Punjabi Movie 2026", "Yaar Jigree Kasooti Degree", null],
  ["Reaction on Yaar Chale Bahar Season 2 Episode 03 - Part 1 Bajwa Reactions", "Yaar Chale Bahar", null],
  ["EP-01 | Intro | Ielts Wale Yaar | Jaskaran Sidhu | New Webseries 2024", "Ielts Wale Yaar", [null, 1]],
  ["PG Wale  Yaar | S-1, EPISODE -1 | Gupta ji ka PG", "PG Wale Yaar", [1, 1]],
  ["PG Wale  Yaar | S-1, EPISODE -1 | Gupta ji ka PG", "Ielts Wale Yaar", null],
  ["Dheeyan Meriyan - Full Ep - 451 - Asha, Sargun, Saanvi, - Zee Punjabi", "Dheeyan Meriyan", [null, 451]],
  ["Dheeyan Meriyan | Full Ep - 373 | Sep 19 2023 | Zee Punjabi", "Dheeyan Meriyan", [null, 373]],
  ["Chor Ki Khoj | Dil Diyaan Gallaan - Dil Ki Baatein | Full Episode | EP 200 | 1 Aug 2023", "Dil Diyaan Gallaan", [null, 200]],
  ["Dil Diyaan Gallaan - Dil Ki Baatein |  Ep 200 & Ep 201 | RECAP", "Dil Diyaan Gallaan", null],
  ["Raula Basement Da | Full Movie | Karamjit Anmol", "Raula Basement Da", null],
  ["New Punjabi Comedy Series | Raula Basement Da |  | Episode 3 | Karamjit Anmol", "Raula Basement Da", [null, 3]],
  ["Raula Basement Da 4 | Karamjit Anmol | Punjabi Web Series 2025", "Raula Basement Da", [null, 4]],
  ["Raula Basement Da | 07 | Punjabi 1080p", "Raula Basement Da", [null, 7]],
  ["Raula Basement Da | 12 Aug 2023", "Raula Basement Da", null],
  ["Raula Basement Da S01E04", "Raula Basement Da", [1, 4]],
  ["Raula Basement Da 1x05", "Raula Basement Da", [1, 5]],
  ["Raula Basement Da 2 Episode 5", "Raula Basement Da", [2, 5]],
  ["Raula Basement Da 3rd Episode", "Raula Basement Da", [null, 3]],
  ["Raula Basement Da Part 3", "Raula Basement Da", [null, 3]],
  ["Raula Basement Da Episode 1-5", "Raula Basement Da", null],
  ["Raula Basement Da Episode 1 to 5 | All Episodes", "Raula Basement Da", null],
  ["ਹੀਰ ਰਾਂਝਾ ਐਪੀਸੋਡ ੫", "ਹੀਰ ਰਾਂਝਾ", [null, 5]],
  ["Cities: Skylines Ultra Mega Maximum 500 meter Tsunami Part 2/2 [4K]", "500 Meter", null],
  ["84 Toh Baad | Episode 2 | Punjabi", "84 Toh Baad", [null, 2]],
  ["Jagta Bhagta •1984 •Episode 1 •Gindu Nagra", "84 Toh Baad", null],
  ["Epic CHOLE BHATURE with Mum - Food from home - Episode 1", "Chole Bhatoore", null],
  ["Far From Home Episode 3", "From", null],
  ["From | Episode 3", "From", [null, 3]],
];
for (const [title, name, want] of cases) test(`${title} / ${name}`, () => assert.deepEqual(read(title, name), want));

const video = (id, title, length = "25:00", more = {}) => ({ id, title, length, channel: "X", views: 100, verified: false, ...more });
const show = { id: "tt1234567", names: ["Raula Basement Da"], seasons: { 1: 5, 2: 5 }, language: "pa" };

test("keeps the right season, and running numbers for later seasons", () => {
  const videos = [video("a", "Raula Basement Da Episode 2"), video("b", "Raula Basement Da Season 2 Episode 2"),
    video("c", "Raula Basement Da Episode 7"), video("d", "Raula Basement Da Season 2 Episode 2", "1:10")];
  assert.deepEqual(rank(videos, show, 1, 2).map(v => v.id), ["a"]);
  assert.deepEqual(rank(videos, show, 2, 2).map(v => v.id).sort(), ["b", "c"]);
});

test("a clear match comes before a lone number", () => {
  const videos = [video("a", "Raula Basement Da 2", "25:00", { views: 9e6 }), video("b", "Raula Basement Da | Episode 2")];
  assert.deepEqual(rank(videos, show, 1, 2).map(v => v.id), ["b", "a"]);
});

test("builds an episode list, without gaps", () => {
  const list = episodeList([video("a", "Raula Basement Da Episode 1"), video("b", "Raula Basement Da Episode 3")], { ...show, seasons: {} });
  assert.deepEqual(list.map(e => e.id), ["tt1234567:1:1", "tt1234567:1:2", "tt1234567:1:3"]);
});

test("skips videos under 15 minutes", () => {
  const videos = [video("a", "Raula Basement Da Episode 2", "14:59"), video("b", "Raula Basement Da Episode 2", "15:00")];
  assert.deepEqual(rank(videos, show, 1, 2).map(v => v.id), ["b"]);
});
