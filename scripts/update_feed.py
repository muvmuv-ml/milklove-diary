#!/usr/bin/env python3
"""Auto-update feed in data.json. Sources (all optional, tolerant):
- X official API if X_BEARER_TOKEN secret set
- Apify actors if APIFY_TOKEN secret set (IG posts/reels, TikTok, X)
No secrets -> exits 0 without changes (assistant still updates manually).
Dedup by URL, prepend new, cap feed 60, updatedAt Asia/Shanghai.
"""
import json, os, sys, urllib.request, urllib.parse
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

def http_json(url, headers=None, data=None, timeout=120):
    req = urllib.request.Request(url, headers=headers or {},
        data=json.dumps(data).encode() if data is not None else None)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read().decode("utf-8", "replace"))

def item(who, platform, handle, text, url, ts=None):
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
    return {"date": date, "title": title,
            "summary": text[:500] or f"{who} 在 {platform} 发布了新动态。",
            "url": url, "source": f"{platform} @{handle}", "who": who}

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
           f"/run-sync-get-dataset-items?token={token}&timeout=110")
    return http_json(url, data=payload)

def from_apify(token):
    out = []
    ig_actor = os.environ.get("APIFY_IG_ACTOR", "apify/instagram-scraper")
    tt_actor = os.environ.get("APIFY_TIKTOK_ACTOR", "clockworks/tiktok-scraper")
    for who, a in ACCOUNTS:
        try:
            rows = apify(ig_actor, {"directUrls": [f"https://www.instagram.com/{a['ig']}/"],
                                    "resultsType": "posts", "resultsLimit": 5}, token)
            for r in rows if isinstance(rows, list) else []:
                url = r.get("url") or r.get("permalink")
                if url:
                    out.append(item(who, "IG 帖子", a["ig"], r.get("caption"), url, r.get("timestamp")))
        except Exception as e:
            print(f"Apify IG {a['ig']}: {e}", file=sys.stderr)
        if a.get("tt"):
            try:
                rows = apify(tt_actor, {"profiles": [a["tt"]], "resultsPerPage": 5}, token)
                for r in rows if isinstance(rows, list) else []:
                    url = r.get("webVideoUrl") or r.get("url")
                    if url:
                        out.append(item(who, "TikTok", a["tt"], r.get("text") or r.get("desc"), url, r.get("createTime")))
            except Exception as e:
                print(f"Apify TikTok {a['tt']}: {e}", file=sys.stderr)
    return out

def main():
    with open(DATA, encoding="utf-8") as f:
        data = json.load(f)
    feed = data.get("feed", [])
    seen = {i.get("url") for i in feed}
    fresh = []
    if os.environ.get("X_BEARER_TOKEN"):
        fresh += from_x_api(os.environ["X_BEARER_TOKEN"])
    if os.environ.get("APIFY_TOKEN"):
        fresh += from_apify(os.environ["APIFY_TOKEN"])
    if not fresh:
        print("no source configured or no items; nothing to do")
        return
    new = [i for i in fresh if i["url"] not in seen]
    # dedup within batch, newest first by date
    uniq, urls = [], set()
    for i in sorted(new, key=lambda x: x["date"], reverse=True):
        if i["url"] not in urls:
            urls.add(i["url"]); uniq.append(i)
    if not uniq:
        print("no new items")
        return
    data["feed"] = (uniq + feed)[:60]
    data["updatedAt"] = datetime.now(SH).strftime("%Y-%m-%d %H:%M Asia/Shanghai")
    with open(DATA, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)
    print(f"added {len(uniq)} items")

if __name__ == "__main__":
    main()
