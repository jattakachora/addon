"""Temporary test: does YouTube answer searches from the build servers? Never merge this."""
import json,time,urllib.request as u,urllib.error
from pathlib import Path
F="contents.twoColumnSearchResultsRenderer.primaryContents.sectionListRenderer.contents.itemSectionRenderer.contents.videoRenderer."
def get(x): return json.load(u.urlopen(u.Request(x,headers={"User-Agent":"nuvio-playlists"}),timeout=30))
out=[]
for m in get("https://addon-aj2.pages.dev/catalog/series/series-punjabi.json")["metas"]:
    t=time.time()
    try:
        body=json.dumps({"context":{"client":{"clientName":"WEB","clientVersion":"2.20261201.00.00","hl":"en","gl":"GB"}},"query":m["name"]+" punjabi episode","params":"EgIQAQ=="}).encode()
        r=u.urlopen(u.Request("https://www.youtube.com/youtubei/v1/search?prettyPrint=false",data=body,headers={"content-type":"application/json","x-goog-fieldmask":F+"videoId,"+F+"title.runs.text"}),timeout=10)
        res=f"ok {r.read().decode().count('videoId')}"
    except urllib.error.HTTPError as e: res=f"HTTP {e.code}"
    except Exception as e: res=type(e).__name__
    out.append([m["name"],res,round(time.time()-t,1)]); print(out[-1],flush=True); time.sleep(2)
Path("site").mkdir(exist_ok=True); Path("site/probe.json").write_text(json.dumps(out)); Path("site/index.html").write_text("test")
