#!/usr/bin/env python3
"""Auto-update feed in data.json. Sources (all optional, tolerant):
- X official API if X_BEARER_TOKEN secret set
- Apify actors if APIFY_TOKEN secret set (IG posts/reels + stories + tagged/mention posts, TikTok, X)

Speed design (Kim: no delay):
- All sources fetch IN PARALLEL (threads); previously sequential, so a new IG
  post waited for stories/mentions/X/TikTok to finish before committing.
- FEED_FAST=1: IG posts only (Milk/Love/Muv). The workflow runs one full
  check, then fast checks ~1 min apart, committing after each, so IG posts
  land in about 1-2 min instead of waiting for the next 5-min cron tick.
- Every source logs row/new counts; an IG-posts failure exits non-zero so
  the Actions run turns red instead of failing silently green.
Dedup by URL, prepend new, cap feed 60, updatedAt Beijing time.
"""
import json, os, sys, urllib.request, urllib.parse
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timezone, timedelta

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA = os.path.join(ROOT, "data.json")
SH = timezone(timedelta(hours=8))
ACCOUNTS = [
    ("Milk", {"ig": "panly.v", "x": "panlyyy", "tt": "panly.v"}),
    ("Love", {"ig": "loverrukk", "x": "loverrukk", "tt": "luvrrukk"}),
    ("Muv", {"ig": "muvmuv.gmmtv", "x": "muvmuv_GMMTV", "tt": "muvmuv.gmmtv"}),
    ("Ditto", {"ig": "dittoseries.th", "x": "dittoseries", "tt": None}),
]

def http_json(url, headers=None, data=None, timeout=100):
    req = urllib.request.Request(url, headers=headers or {},
        data=json.dumps(data).encode() if data is not None else None)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def item(who, platform, handle, text, url, ts=None, img=None):
    text = (text or "").strip()
    date = datetime.now(SH).strftime("%Y-%m-%d")
    if ts:
        try:
            date = datetime.fromtimestamp(float(ts), SH).strftime("%Y-%m-%d")
        except Exception:
            try:
                date = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(SH).strftime("%Y-%m-%d")
            except Exception:
                pass
    title = f"{who} {platform} 新动态" + (f"：{text[:40]}" if text else "")
    it = {"date": date, "title": title,
            "summary": text[:500] or f"{who} 在 {platform} 发布了新动态。",
            "url": url, "source": f"{platform} @{handle}", "who": who}
    if img: it["img"] = img
    return it

def first_img(r):
    """Best-effort cover image from Apify rows (IG/TikTok/X field variants)."""
    if not isinstance(r, dict): return None
    for k in ("displayUrl","imageUrl","thumbnailUrl","thumbnail","coverUrl","dynamicCover","media_url_https","preview_image_url"):
        if isinstance(r.get(k), str) and r[k].startswith("http"): return r[k]
    for k in ("images","childPosts","covers","media","extendedEntities","attachments"):
        v = r.get(k)
        if isinstance(v, list):
            for x in v:
                if isinstance(x, str) and x.startswith("http"): return x
                got = first_img(x)
                if got: return got
        elif isinstance(v, dict):
            got = first_img(v)
            if got: return got
    for k in ("videoMeta","image_versions2","video_versions"):
        got = first_img(r.get(k)) if isinstance(r.get(k),(dict,list)) else None
        if got: return got
    cands = ((r.get("image_versions2") or {}).get("candidates") or []) if isinstance(r.get("image_versions2"),dict) else []
    for c in cands:
        if isinstance(c,dict) and str(c.get("url","")).startswith("http"): return c["url"]
    return None

def from_x_api(token):
    out = []
    for who, a in ACCOUNTS:
        try:
            u = http_json(f"https://api.x.com/2/users/by/username/{a['x']}",
                          {"Authorization": f"Bearer {token}"})
            uid = u["data"]["id"]
            t = http_json(f"https://api.x.com/2/users/{uid}/tweets?max_results=5&tweet.fields=created_at",
                          {"Authorization": f"Bearer {token}"})
            for tw in t.get("data", []):
                out.append(item(who, "X", a["x"], tw.get("text"),
                                f"https://x.com/{a['x']}/status/{tw['id']}", tw.get("created_at")))
        except Exception as e:
            print(f"X {a['x']}: {e}", file=sys.stderr)
    return out

def apify(actor, payload, token):
    url = (f"https://api.apify.com/v2/acts/{urllib.parse.quote(actor, safe='')}"
           f"/run-sync-get-dataset-items?token={token}&timeout=90")
    return http_json(url, data=payload)

def recent(ts, hours=36):
    if not ts: return False
    try: t=datetime.fromtimestamp(float(ts), timezone.utc)
    except Exception:
        try: t=datetime.fromisoformat(str(ts).replace("Z","+00:00"))
        except Exception: return False
    if t.tzinfo is None: t=t.replace(tzinfo=timezone.utc)
    return datetime.now(timezone.utc)-t <= timedelta(hours=hours)

TAG_WHITELIST = {"gmmtv","gmm25","one31","oned","milkfamily__","loveofficialth","loveofficialth2","dittoseries.th"}
def usernames(v):
    out=set()
    if isinstance(v,str): out.add(v.lower().lstrip("@"))
    elif isinstance(v,dict):
        for k in ("username","userName","handle","name"):
            if isinstance(v.get(k),str): out.add(v[k].lower().lstrip("@"))
        for x in v.values(): out |= usernames(x)
    elif isinstance(v,list):
        for x in v: out |= usernames(x)
    return out
def worthy_tag(r, owner):
    if owner in TAG_WHITELIST: return True
    if r.get("verified") or r.get("ownerVerified") or r.get("isVerified"): return True
    likes=r.get("likesCount") or 0; comments=r.get("commentsCount") or 0
    views=r.get("videoViewCount") or r.get("videoPlayCount") or 0
    return likes>=1000 or comments>=50 or views>=10000

IG = {a["ig"].lower(): who for who, a in ACCOUNTS}
TT = {a["tt"].lower(): who for who, a in ACCOUNTS if a.get("tt")}

def src_ig_posts(token, fast=False):
    handles = [h for h, w in IG.items() if not fast or w != "Ditto"]
    rows = apify(os.environ.get("APIFY_IG_ACTOR", "apify/instagram-scraper"),
        {"directUrls": [f"https://www.instagram.com/{h}/" for h in handles],
         "resultsType": "posts", "resultsLimit": 2}, token)
    out = []
    for r in rows if isinstance(rows, list) else []:
        h = str(r.get("ownerUsername") or "").lower(); url = r.get("url") or r.get("permalink")
        if url and h in IG and recent(r.get("timestamp")):
            out.append(item(IG[h], "IG 帖子", h, r.get("caption"), url, r.get("timestamp"), first_img(r)))
    return out, len(rows) if isinstance(rows, list) else 0

def src_ig_stories(token):
    rows = apify(os.environ.get("APIFY_IG_ACTOR", "apify/instagram-scraper"),
        {"directUrls": [f"https://www.instagram.com/{h}/" for h in IG],
         "resultsType": "stories", "resultsLimit": 20}, token)
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict): continue
        h = str(r.get("ownerUsername") or r.get("username") or
                (r.get("owner") or {}).get("username") or
                (r.get("user") or {}).get("username") or "").lower().lstrip("@")
        if h not in IG:
            src = str(r.get("inputUrl") or r.get("url") or "").lower()
            hit = [x for x in IG if f"/{x}/" in src or f"stories/{x}/" in src]
            h = hit[0] if hit else ""
        if h not in IG: continue
        ts = (r.get("timestamp") or r.get("takenAt") or r.get("taken_at") or
              r.get("takenAtTimestamp") or r.get("taken_at_date") or r.get("createdAt"))
        if ts and not recent(ts, hours=25): continue
        sid = str(r.get("id") or r.get("pk") or r.get("story_pk") or r.get("storyId") or "").split("_")[0]
        url = (r.get("story_permalink") or r.get("storyPermalink") or r.get("permalink") or "")
        if "/stories/" not in str(url):
            url = f"https://www.instagram.com/stories/{h}/{sid}" if sid.isdigit() else ""
        if not url: continue
        text = str(r.get("caption") or r.get("text") or "").strip()
        mentions = sorted(usernames(r.get("mentions")) | usernames(r.get("taggedUsers")))
        when = ""
        if ts:
            try: when = datetime.fromtimestamp(float(ts), SH).strftime("%Y-%m-%d %H:%M")
            except Exception:
                try: when = datetime.fromisoformat(str(ts).replace("Z", "+00:00")).astimezone(SH).strftime("%Y-%m-%d %H:%M")
                except Exception: pass
        who = IG[h]
        it = item(who, "IG 快拍", h, text, url, ts, first_img(r))
        it["title"] = f"{who} 快拍" + (f"：{text[:40]}" if text else "")
        bits = [f"{who} 于 {when}（北京时间）发布快拍" if when else f"{who} 发布了新快拍"]
        if text: bits.append(text[:300])
        if mentions: bits.append("提及 " + "、".join("@" + m for m in mentions))
        music = r.get("musicInfo") or r.get("music") or {}
        song = (music.get("songName") or music.get("title") or "") if isinstance(music, dict) else ""
        if song: bits.append(f"配乐《{song}》")
        if r.get("videoUrl") or r.get("video_url") or str(r.get("mediaType") or r.get("media_type")) in ("2", "Video", "video"):
            bits.append("视频快拍")
        it["summary"] = "；".join(bits) + "。"
        out.append(it)
    return out, len(rows) if isinstance(rows, list) else 0

def src_ig_mentions(token):
    targets = {a["ig"].lower(): who for who, a in ACCOUNTS if who != "Ditto"}
    rows = apify(os.environ.get("APIFY_IG_ACTOR", "apify/instagram-scraper"),
        {"directUrls": [f"https://www.instagram.com/{h}/" for h in targets],
         "resultsType": "mentions", "resultsLimit": 10, "addParentData": True}, token)
    out = []
    for r in rows if isinstance(rows, list) else []:
        owner = str(r.get("ownerUsername") or "").lower(); url = r.get("url") or r.get("permalink")
        if not url or not owner or owner in IG or not recent(r.get("timestamp")): continue
        tagged = usernames(r.get("taggedUsers")) | usernames(r.get("mentions")) | usernames(r.get("coauthors"))
        hit = [h for h in targets if h in tagged]
        if not hit:
            src = str(r.get("inputUrl") or "").lower()
            hit = [h for h in targets if f"/{h}/" in src]
        if not hit or not worthy_tag(r, owner): continue
        who = "MilkLove" if {"panly.v", "loverrukk"} <= set(hit) else targets[hit[0]]
        text = (r.get("caption") or "").strip()
        it = item(who, "IG 帖子", owner, text, url, r.get("timestamp"), first_img(r))
        it["title"] = f"@{owner} 艾特 {who}" + (f"：{text[:40]}" if text else "")
        it["source"] = f"IG 帖子 @{owner}（艾特 {'、'.join('@' + h for h in hit)}）"
        out.append(it)
    return out, len(rows) if isinstance(rows, list) else 0

def src_x(token):
    xmap = {a["x"].lower(): who for who, a in ACCOUNTS}
    q = " OR ".join([f"from:{h}" for h in xmap] + [f"@{h}" for h in list(xmap)[:3]])
    rows = apify(os.environ.get("APIFY_X_ACTOR", "danek/twitter-scraper"),
        {"searchTerms": [f"({q}) -filter:replies"], "sort": "Latest", "maxItems": 20}, token)
    out = []
    for r in rows if isinstance(rows, list) else []:
        if not isinstance(r, dict): continue
        author = r.get("author") or r.get("user") or {}
        h = str((author.get("userName") or author.get("username") or author.get("screen_name") or
                 r.get("authorUsername") or r.get("username") or "")).lower().lstrip("@")
        ts = r.get("createdAt") or r.get("created_at") or r.get("timestamp") or r.get("date")
        if not h or not recent(ts): continue
        tid = str(r.get("id") or r.get("id_str") or r.get("tweetId") or "")
        url = r.get("url") or r.get("twitterUrl") or (f"https://x.com/{h}/status/{tid}" if tid else "")
        if not url or "/status/" not in str(url): continue
        text = str(r.get("text") or r.get("full_text") or r.get("content") or "").strip()
        if h in xmap:
            out.append(item(xmap[h], "X", h, text, url, ts, first_img(r))); continue
        likes = r.get("likeCount") or r.get("favorite_count") or r.get("likes") or 0
        verified = author.get("isVerified") or author.get("verified") or r.get("verified")
        if h not in TAG_WHITELIST and not verified and (likes or 0) < 1000: continue
        hit = [x for x in list(xmap)[:3] if f"@{x}" in text.lower()]
        if not hit: continue
        who = "MilkLove" if {"panlyyy", "loverrukk"} <= set(hit) else xmap[hit[0]]
        it = item(who, "X", h, text, url, ts, first_img(r))
        it["title"] = f"@{h} 艾特 {who}" + (f"：{text[:40]}" if text else "")
        it["source"] = f"X @{h}（艾特 {'、'.join('@' + x for x in hit)}）"
        out.append(it)
    return out, len(rows) if isinstance(rows, list) else 0

def src_tiktok(token):
    rows = apify(os.environ.get("APIFY_TIKTOK_ACTOR", "clockworks/tiktok-scraper"),
        {"profiles": list(TT), "resultsPerPage": 2}, token)
    out = []
    for r in rows if isinstance(rows, list) else []:
        h = str((r.get("authorMeta") or {}).get("name") or "").lower(); url = r.get("webVideoUrl") or r.get("url")
        if url and h in TT and recent(r.get("createTimeISO") or r.get("createTime")):
            out.append(item(TT[h], "TikTok", h, r.get("text") or r.get("desc"), url,
                            r.get("createTimeISO") or r.get("createTime"), first_img(r)))
    return out, len(rows) if isinstance(rows, list) else 0

def from_apify(token, fast=False):
    """Fetch sources in parallel. Returns (items, ig_posts_failed)."""
    minute = datetime.now(timezone.utc).minute
    tasks = {"IG posts": lambda: src_ig_posts(token, fast)}
    if not fast:
        # Gates align with the workflow cron (minute 1,6,11,...):
        # stories every 10m, mentions every 30m, X/TikTok every 15m.
        if minute % 10 < 5 or os.environ.get("FORCE_STORIES"):
            tasks["IG stories"] = lambda: src_ig_stories(token)
        if minute % 30 < 5 or os.environ.get("FORCE_TAGGED"):
            tasks["IG mentions"] = lambda: src_ig_mentions(token)
        if minute % 15 < 5 or os.environ.get("FORCE_X"):
            tasks["X"] = lambda: src_x(token)
            tasks["TikTok"] = lambda: src_tiktok(token)
    out, ig_failed = [], False
    with ThreadPoolExecutor(max_workers=len(tasks)) as pool:
        futures = {pool.submit(fn): name for name, fn in tasks.items()}
        for fut, name in futures.items():
            try:
                items, rows = fut.result()
                print(f"{name}: {rows} rows, {len(items)} recent items")
                out += items
            except Exception as e:
                print(f"{name} FAILED: {e}", file=sys.stderr)
                if name == "IG posts":
                    ig_failed = True
    return out, ig_failed

def main():
    fast = bool(os.environ.get("FEED_FAST"))
    with open(DATA, encoding="utf-8") as f:
        data = json.load(f)
    feed = data.get("feed", [])
    seen = {(i.get("url") or "").split("?")[0].rstrip("/") for i in feed}
    fresh, ig_failed = [], False
    if os.environ.get("X_BEARER_TOKEN") and not fast:
        fresh += from_x_api(os.environ["X_BEARER_TOKEN"])
    if os.environ.get("APIFY_TOKEN"):
        items, ig_failed = from_apify(os.environ["APIFY_TOKEN"], fast)
        fresh += items
    if not fresh:
        print("no items fetched; nothing to do")
        sys.exit(1 if ig_failed else 0)
    by_url = {(i.get("url") or "").split("?")[0].rstrip("/"): i for i in feed}
    backfilled = 0
    for i in fresh:
        old = by_url.get(i["url"].split("?")[0].rstrip("/"))
        if old is not None and i.get("img") and not old.get("img"):
            old["img"] = i["img"]; backfilled += 1
    new = [i for i in fresh if i["url"].split("?")[0].rstrip("/") not in seen]
    uniq, urls = [], set()
    for i in sorted(new, key=lambda x: x["date"], reverse=True):
        if i["url"] not in urls:
            urls.add(i["url"]); uniq.append(i)
    if not uniq and not backfilled:
        print("no new items")
        sys.exit(1 if ig_failed else 0)
    data["feed"] = (uniq + feed)[:60]
    data["updatedAt"] = datetime.now(SH).strftime("%Y-%m-%d %H:%M 北京时间")
    with open(DATA, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"added {len(uniq)} items, backfilled {backfilled} images")
    for i in uniq:
        print("NEW:", i["source"], i["url"])
    sys.exit(1 if ig_failed else 0)

if __name__ == "__main__":
    main()
