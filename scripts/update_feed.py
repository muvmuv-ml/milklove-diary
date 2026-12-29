#!/usr/bin/env python3
"""Auto-update feed in data.json (Milk/Love/Muv/Ditto: IG posts+stories+
mentions, X, TikTok) via Apify actors.

Bugs fixed 2026-12-23 (why auto-fetch kept missing new posts):
1. X used the apidojo/tweet-scraper payload ({searchTerms,sort,maxItems})
   against danek/twitter-scraper, whose real input is
   {query, search_type, max_posts} / {username, max_posts} and whose rows
   carry tweet_id/screen_name/created_at/favorites. X never returned a row.
2. Sources fetched in PARALLEL: Apify free plan allows 1 concurrent actor
   run, so parallel runs failed/timed out. Now sequential, IG first.
3. Script exited non-zero on IG failure AFTER writing data.json; the old
   workflow's separate commit step is skipped on failure, so fetched items
   were thrown away. Now the script commits+pushes itself after EACH source
   (when running in GitHub Actions), then reports failure at the end.
4. Minute-of-hour gates (stories %10, X %15, mentions %30) assumed runs
   start on schedule; GitHub delays/drops scheduled runs, so gates randomly
   skipped sources. Now due-checks use persisted timestamps in
   data.json:autoState, and every run writes a heartbeat there as evidence.
5. Twitter-format dates ("Wed Dec 23 12:00:00 +0000 2026") failed ISO
   parsing, so recent() dropped X rows. Now parsed.
6. onlyPostsNewerThan / since: filters so quiet runs return ~0 billed rows
   instead of re-billing the latest posts every 5 minutes (Apify free
   quota ~$5/mo would otherwise burn in about a day of real 5-min runs).
7. Apify token sent as Authorization header, not in the URL (log leakage);
   HTTP error bodies included in log messages.
Dedup by URL, newest first, cap feed 160, updatedAt Beijing time.

2026-12-23 (Kim: 同步时直接中文翻译 + 图片下载下来放上去方便保存):
8. Captions are machine-translated to Chinese at fetch time (Google gtx,
   no key; glossary fixes ปิดกล้อง=杀青 etc.), original kept in
   item["original"] so fans can verify. Translation failure never blocks
   the item: raw text is stored and a later run backfills the translation.
9. ALL images of a post (carousel childPosts, X media, TikTok cover) are
   downloaded into feed-media/ in the repo and committed with data.json;
   item["imgs"]=[{s:display,f:full}] so fans can save originals from the
   site instead of hotlinked CDN URLs that expire. Outside GitHub Actions
   remote URLs are kept (local binary files cannot be pushed by hand).
   Media folders of items that fall out of the 160-item feed are pruned.
10. Videos are NOT images (Kim 2026-12-23: 有的原图是视频，不能把视频
   变成一张图): Reels/video stories/TikTok/X videos keep their mp4 in
   item["media"]=[{type:"video",src,poster}] (downloaded to feed-media/
   as .mp4 when <=40MB), the cover is only the poster, and the site plays
   the video inline with a 保存视频 button instead of 保存原图. Mixed
   carousels keep image/video order in item["media"].
11. MULTI-IMAGE COMPLETENESS (Kim 2026-12-24, after a 4-photo Xiaohongshu
   post went up with only 1 photo): every post's media count is checked
   against the source row (childPosts / carousel count / media list).
   If fewer were fetched than the source has, the item is flagged
   mediaIncomplete with mediaExpected/mediaMissing, its summary says
   plainly how many are missing and that backfill continues, and later
   runs keep retrying (merge upgrades an item when a fuller fetch lands,
   backfill_media re-resolves incomplete X/TikTok items, audit_feed
   re-checks the whole feed incl. manual entries). Never silently
   publish 1 photo of a multi-photo post as if it were complete.
"""
import copy, hashlib, json, os, re, shutil, subprocess, sys, tempfile, time, urllib.request, urllib.parse, urllib.error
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
IG = {a["ig"].lower(): who for who, a in ACCOUNTS}
TT = {a["tt"].lower(): who for who, a in ACCOUNTS if a.get("tt")}
XMAP = {a["x"].lower(): who for who, a in ACCOUNTS}
TAG_WHITELIST = {"gmmtv", "gmm25", "one31", "oned", "milkfamily__",
                 "loveofficialth", "loveofficialth2", "dittoseries.th"}

# ---------------------------------------------------------------- utilities
def parse_ts(ts):
    """Epoch seconds from epoch / ISO / Twitter date formats, else None."""
    if ts is None or ts == "":
        return None
    try:
        return float(ts)
    except (TypeError, ValueError):
        pass
    s = str(ts).strip()
    try:
        return datetime.fromisoformat(s.replace("Z", "+00:00")).timestamp()
    except ValueError:
        pass
    for fmt in ("%a %b %d %H:%M:%S %z %Y", "%Y-%m-%d %H:%M:%S",
                "%Y-%m-%dT%H:%M:%S", "%Y-%m-%d"):
        try:
            dt = datetime.strptime(s, fmt)
            if dt.tzinfo is None:
                dt = dt.replace(tzinfo=timezone.utc)
            return dt.timestamp()
        except ValueError:
            continue
    return None

def recent(ts, hours=36):
    epoch = parse_ts(ts)
    if epoch is None:
        return False
    return time.time() - epoch <= hours * 3600

def http_json(url, headers=None, data=None, timeout=200):
    req = urllib.request.Request(url, headers=headers or {},
        data=json.dumps(data).encode() if data is not None else None)
    if data is not None:
        req.add_header("Content-Type", "application/json")
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            return json.loads(r.read().decode("utf-8", "replace"))
    except urllib.error.HTTPError as e:
        body = e.read().decode("utf-8", "replace")[:300]
        raise RuntimeError(f"HTTP {e.code}: {body}") from None

def apify(actor, payload, token):
    url = (f"https://api.apify.com/v2/acts/{urllib.parse.quote(actor, safe='')}"
           f"/run-sync-get-dataset-items?timeout=170")
    rows = http_json(url, {"Authorization": f"Bearer {token}"}, payload)
    return rows if isinstance(rows, list) else []

_TRANS_CACHE = {}
_GLOSSARY = [("关掉相机", "杀青"), ("关闭相机", "杀青"), ("关相机", "杀青"),
             ("打开相机", "开机"), ("开启相机", "开机")]

def has_foreign(text):
    """True when text has Thai or mostly non-Chinese letters worth translating."""
    if not text:
        return False
    if re.search(r"[\u0e00-\u0e7f]", text):
        return True
    letters = re.findall(r"[A-Za-z]", text)
    cjk = re.findall(r"[\u4e00-\u9fff]", text)
    return len(letters) >= 8 and len(letters) > len(cjk) * 2

def translate_zh(text):
    """Machine-translate to Simplified Chinese; None on any failure."""
    text = (text or "").strip()
    if not text or not has_foreign(text):
        return None
    if text in _TRANS_CACHE:
        return _TRANS_CACHE[text]
    out = None
    try:
        q = urllib.parse.quote(text[:1500])
        url = ("https://translate.googleapis.com/translate_a/single"
               f"?client=gtx&sl=auto&tl=zh-CN&dt=t&q={q}")
        req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=12) as r:
            data = json.loads(r.read().decode("utf-8", "replace"))
        out = "".join(seg[0] for seg in data[0] if seg and seg[0]).strip()
        for wrong, right in _GLOSSARY:
            out = out.replace(wrong, right)
        if not out or out == text:
            out = None
    except Exception as e:
        print(f"translate failed: {e}", file=sys.stderr)
        out = None
    _TRANS_CACHE[text] = out
    return out

def all_imgs(r):
    """All image URLs of a post, ordered, deduped; avatars excluded."""
    out = []
    def add(u):
        if isinstance(u, str) and u.startswith("http") and u not in out \
                and "profile" not in u.lower() and "avatar" not in u.lower():
            out.append(u)
    if not isinstance(r, dict):
        return out
    for child in r.get("childPosts") or []:
        if isinstance(child, dict) and not is_video_row(child):
            add(child.get("displayUrl") or child.get("imageUrl"))
    for u in r.get("images") or []:
        add(u if isinstance(u, str) else
            (u.get("displayUrl") or u.get("url")) if isinstance(u, dict) else None)
    for k in ("media", "media_urls", "photos", "attachments"):
        for x in r.get(k) or []:
            if isinstance(x, str):
                add(x)
            elif isinstance(x, dict):
                add(x.get("media_url_https") or x.get("media_url") or
                    x.get("url") or x.get("displayUrl") or
                    x.get("preview_image_url"))
    ext = r.get("extendedEntities") or r.get("extended_entities") or {}
    if isinstance(ext, dict):
        for x in ext.get("media") or []:
            if isinstance(x, dict):
                add(x.get("media_url_https") or x.get("media_url"))
    for k in ("covers",):
        for x in r.get(k) or []:
            add(x if isinstance(x, str) else None)
    for k in ("displayUrl", "imageUrl", "dynamicCover", "coverUrl",
              "thumbnailUrl", "media_url_https", "preview_image_url"):
        add(r.get(k))
    return out[:20]

def _is_url(u):
    return isinstance(u, str) and u.startswith("http")

def pick_variant(variants):
    """Phone-playable mp4 variant: highest bitrate <=3Mbps (720p-ish).
    The top variant can be 4K/150MB, which iOS shows as black screen
    with a slashed play icon and can never be stored in the repo."""
    vs=[v for v in variants if isinstance(v,dict) and _is_url(v.get("url"))]
    if not vs: return None
    vs.sort(key=lambda v: v.get("bitrate") or 0)
    ok=[v for v in vs if 0 < (v.get("bitrate") or 0) <= 3000000]
    return (ok[-1] if ok else vs[0])["url"]

def video_url_of(r):
    """Direct mp4 URL of a row/child across IG / X / TikTok shapes."""
    if not isinstance(r, dict):
        return None
    for k in ("videoUrl", "video_url", "playAddr", "downloadAddr",
              "videoPlayUrl", "video_download_url"):
        if _is_url(r.get(k)):
            return r[k]
    vm = r.get("videoMeta") or {}
    if isinstance(vm, dict):
        for k in ("downloadAddr", "playAddr", "videoUrl", "url"):
            if _is_url(vm.get(k)):
                return vm[k]
    for k in ("video_versions", "videoVersions"):
        for v in r.get(k) or []:
            if isinstance(v, dict) and _is_url(v.get("url")):
                return v["url"]
    vi = r.get("video_info") or r.get("videoInfo") or {}
    if isinstance(vi, dict):
        variants = [v for v in vi.get("variants") or []
                    if isinstance(v, dict) and _is_url(v.get("url"))
                    and ("mp4" in str(v.get("content_type") or "")
                         or ".mp4" in v["url"])]
        if variants:
            return pick_variant(variants)
    for k in ("mediaUrls", "media_urls"):
        for u in r.get(k) or []:
            if _is_url(u) and ".mp4" in u.split("?")[0]:
                return u
    return None

def is_video_row(r):
    if not isinstance(r, dict):
        return False
    if video_url_of(r):
        return True
    t = str(r.get("type") or r.get("mediaType") or r.get("media_type")
            or r.get("productType") or "").lower()
    return t in ("video", "reel", "clips", "2") or bool(r.get("isVideo"))

def all_media(r):
    """Ordered [{type:image,s,f}|{type:video,src,poster}] for a post.

    A video's cover is its poster only -- never an image entry -- so the
    site cannot offer 保存原图 for what is really a video.
    """
    out, seen = [], set()
    def add_img(u):
        if _is_url(u) and u not in seen and "profile" not in u.lower() \
                and "avatar" not in u.lower():
            seen.add(u)
            out.append({"type": "image", "s": u, "f": u})
    def add_vid(src, poster=None):
        if _is_url(src) and src not in seen:
            seen.add(src)
            out.append({"type": "video", "src": src,
                        "poster": poster if _is_url(poster) else ""})
    if not isinstance(r, dict):
        return out
    children = [c for c in r.get("childPosts") or [] if isinstance(c, dict)]
    if children:
        for c in children:
            v = video_url_of(c)
            if v or is_video_row(c):
                add_vid(v, c.get("displayUrl") or c.get("imageUrl"))
            else:
                add_img(c.get("displayUrl") or c.get("imageUrl"))
        return out[:20]
    # X extended entities carry the real mp4 variants.
    ext = r.get("extendedEntities") or r.get("extended_entities") or {}
    if isinstance(ext, dict) and ext.get("media"):
        for x in ext["media"]:
            if not isinstance(x, dict):
                continue
            poster = x.get("media_url_https") or x.get("media_url")
            v = video_url_of(x)
            if v or str(x.get("type") or "").lower() in ("video", "animated_gif"):
                add_vid(v, poster)
            else:
                add_img(poster)
        if out:
            return out[:20]
    v = video_url_of(r)
    if v or is_video_row(r):
        add_vid(v, first_img(r))
        return out
    for u in all_imgs(r):
        add_img(u)
    return out[:20]



def expected_media_count(r):
    """How many media items the SOURCE post has, from its own row fields
    (childPosts, carousel/media counts, media lists). None if unknown.
    Used to catch a multi-photo post fetched with only some photos."""
    if not isinstance(r, dict):
        return None
    counts = []
    for k in ("carouselMediaCount", "carousel_media_count", "mediaCount",
              "media_count", "childCount", "imageCount", "photoCount",
              "imagesCount", "media_count_total"):
        v = r.get(k)
        if isinstance(v, int) and v > 0:
            counts.append(v)
    for k in ("childPosts", "carouselMedia", "carousel_media", "images",
              "photos"):
        v = r.get(k)
        if isinstance(v, list) and v:
            counts.append(len(v))
    ext = r.get("extendedEntities") or r.get("extended_entities") or {}
    if isinstance(ext, dict) and isinstance(ext.get("media"), list) and ext["media"]:
        counts.append(len(ext["media"]))
    if isinstance(r.get("mediaDetails"), list) and r["mediaDetails"]:
        counts.append(len(r["mediaDetails"]))
    return max(counts) if counts else None

def actual_media_count(it):
    """Media actually stored on a feed item (images+videos, deduped
    across media/imgs/videos representations)."""
    media = it.get("media") or []
    if media:
        # Empty-src slots are placeholders for missing media, not stored
        # media; counting them cleared mediaIncomplete on every heartbeat.
        return sum(1 for m in media
                   if isinstance(m, dict) and (m.get("src") or m.get("s")
                                               or m.get("f")))
    imgs = len(it.get("imgs") or [])
    vids = len(it.get("videos") or [])
    if imgs or vids:
        return imgs + vids
    return 1 if it.get("img") else 0

_MISSING_NOTE = re.compile(r"\s*⚠️[^。]*。?")  # strip legacy warning notes; never shown to readers

def mark_media_completeness(it, expected=None):
    """Flag an item whose fetched media is fewer than the source post's,
    and say so in its summary. Clears the flag+note once complete.
    Returns True if the item changed."""
    if expected is None:
        expected = it.get("mediaExpected")
    if not expected:
        return False
    actual = actual_media_count(it)
    changed = False
    if it.get("mediaExpected") != expected:
        it["mediaExpected"] = expected; changed = True
    summary = _MISSING_NOTE.sub("", it.get("summary") or "")
    for _k in ("summaryEn", "summaryTh"):
        if it.get(_k):
            _clean = re.sub(r"\s*⚠️.*$", "", it[_k], flags=re.S).strip()
            if _clean != it[_k]:
                it[_k] = _clean; changed = True
    if actual < expected:
        missing = expected - actual
        if it.get("mediaMissing") != missing or not it.get("mediaIncomplete"):
            changed = True
        it["mediaMissing"] = missing
        it["mediaIncomplete"] = True
        # No warning text in summary (user request 2026-12-25):
        # completeness is tracked only via mediaIncomplete/mediaMissing.
        new_summary = summary.strip()
        if new_summary != it.get("summary"):
            it["summary"] = new_summary; changed = True
        print(f"MEDIA INCOMPLETE {it.get('url')}: {actual}/{expected}, "
              f"missing {missing}", file=sys.stderr)
    else:
        if it.pop("mediaIncomplete", None) is not None: changed = True
        if it.pop("mediaMissing", None) is not None: changed = True
        if summary != it.get("summary"):
            it["summary"] = summary; changed = True
    return changed

def audit_feed(data):
    """Re-check every feed item (incl. manual entries like Xiaohongshu)
    for multi-media completeness. Expected count comes from the item's
    mediaExpected, else from a claimed count in its title/summary
    (e.g. '发 4 张图' / '6 图帖子'). Returns list of incomplete items."""
    incomplete = []
    for it in data.get("feed", []):
        expected = it.get("mediaExpected")
        if not expected:
            txt = f"{it.get('title','')} {it.get('summary','')}"
            claimed = [int(n) for n in re.findall(
                r"(\d+)\s*(?:张图|图帖|图|个媒体)", txt)]
            expected = max(claimed) if claimed else None
        if expected:
            mark_media_completeness(it, expected)
        if it.get("mediaIncomplete"):
            incomplete.append(it)
    if incomplete:
        data.setdefault("autoState", {})["mediaIncomplete"] = [
            {"url": it.get("url"), "expected": it.get("mediaExpected"),
             "missing": it.get("mediaMissing")} for it in incomplete]
    elif "autoState" in data:
        data["autoState"].pop("mediaIncomplete", None)
    return incomplete

def download_media(url, media):
    """Download media into feed-media/ (Actions only, where git can commit
    binaries). Images -> N.jpg, videos -> N.mp4 (<=40MB; bigger/failed
    keep the remote src so the video still plays). Outside Actions the
    remote URLs are kept as-is."""
    if not media:
        return []
    if not os.environ.get("GITHUB_ACTIONS"):
        return media
    slug = hashlib.md5(url.split("?")[0].encode()).hexdigest()[:10]
    folder = os.path.join(ROOT, "feed-media", slug)
    def fetch(src, rel, is_vid):
        """Download src to rel; return rel on success, None on failure."""
        dest = os.path.join(ROOT, rel)
        cap = 40 * 1024 * 1024 if is_vid else 12 * 1024 * 1024
        if os.path.exists(dest) and os.path.getsize(dest) > 0:
            return rel
        if not _is_url(src):
            return None
        try:
            hdrs = {"User-Agent": "Mozilla/5.0"}
            if "tiktok" in src: hdrs["Referer"] = "https://www.tiktok.com/"
            if "twimg" in src: hdrs["Referer"] = "https://x.com/"
            if "api.apify.com" in src and os.environ.get("APIFY_TOKEN"):
                hdrs["Authorization"] = f"Bearer {os.environ['APIFY_TOKEN']}"
            req = urllib.request.Request(src, headers=hdrs)
            with urllib.request.urlopen(req, timeout=60) as resp:
                ctype = resp.headers.get_content_type()
                data = resp.read(cap + 1)
            want = "video/" if is_vid else "image/"
            if len(data) > cap:
                raise ValueError(f"too large: {len(data)}B")
            # Supabase merch bucket rejects video/mp4, so manually
            # synced story videos are stored there under an image mime;
            # accept by mp4 magic (ftyp box) so Actions can localize.
            is_mp4 = len(data) > 8 and data[4:8] == b"ftyp"
            if not (ctype.startswith(want) or ctype == "application/octet-stream"
                    or (is_vid and is_mp4)) or len(data) < 1000:
                raise ValueError(f"not {'a video' if is_vid else 'an image'}: {ctype} {len(data)}B")
            os.makedirs(folder, exist_ok=True)
            with open(dest, "wb") as f:
                f.write(data)
            print(f"downloaded {rel} ({len(data)}B)")
            return rel
        except Exception as e:
            print(f"media download failed {src[:80]}: {e}", file=sys.stderr)
            return None
    out = []
    for i, m in enumerate(media, 1):
        is_vid = m.get("type") == "video"
        src = m.get("src") if is_vid else m.get("f")
        if not src and not (is_vid and m.get("poster")):
            out.append(m)
            continue
        rel = f"feed-media/{slug}/{i}.{'mp4' if is_vid else 'jpg'}"
        got = fetch(src, rel, is_vid) if src else None
        if is_vid:
            nm = {**m, "src": got or src or ""}
            # Poster CDN links expire; store the cover in-site too.
            prel = f"feed-media/{slug}/{i}-poster.jpg"
            pgot = fetch(m.get("poster"), prel, False)
            if pgot:
                nm["poster"] = pgot
            out.append(nm)
        else:
            out.append({"type": "image", "s": got, "f": got} if got else m)
    return out

def item(who, platform, handle, text, url, ts=None, img=None, imgs=None, media=None, expected=None):
    text = (text or "").strip()
    epoch = parse_ts(ts)
    date = datetime.fromtimestamp(epoch, SH).strftime("%Y-%m-%d") if epoch \
        else datetime.now(SH).strftime("%Y-%m-%d")
    zh = translate_zh(text)
    shown = zh or text
    snippet = re.sub(r"[#@]\S+", "", shown).strip(" \n")[:40]
    title = f"{who} {platform} 新动态" + (f"：{snippet}" if snippet else "")
    it = {"date": date, "title": title,
          "summary": shown[:500] or f"{who} 在 {platform} 发布了新动态。",
          "url": url, "source": f"{platform} @{handle}", "who": who}
    if zh:
        it["original"] = text[:500]
    if epoch:
        it["ts"] = int(epoch)
    if media is None:
        media = [{"type": "image", "s": u, "f": u}
                 for u in (imgs or ([img] if img else []))]
    media = download_media(url, media)
    if media:
        it["media"] = media
        vids = [m for m in media if m.get("type") == "video"]
        pics = [m for m in media if m.get("type") == "image"]
        if vids:
            it["videos"] = [{"src": m.get("src", ""), "poster": m.get("poster", "")}
                            for m in vids]
            it["isVideo"] = not pics
        if pics:
            it["imgs"] = [{"s": m["s"], "f": m["f"]} for m in pics]
            it["img"] = pics[0]["s"]
        elif vids and vids[0].get("poster"):
            it["img"] = vids[0]["poster"]  # poster only, never 保存原图
    elif img:
        it["img"] = img
    mark_media_completeness(it, expected)
    return it

def first_img(r):
    if not isinstance(r, dict):
        return None
    for k in ("displayUrl", "imageUrl", "thumbnailUrl", "thumbnail",
              "coverUrl", "dynamicCover", "media_url_https",
              "preview_image_url", "media_url"):
        if isinstance(r.get(k), str) and r[k].startswith("http"):
            return r[k]
    for k in ("images", "childPosts", "covers", "media", "media_urls",
              "extendedEntities", "attachments", "photos"):
        v = r.get(k)
        if isinstance(v, list):
            for x in v:
                if isinstance(x, str) and x.startswith("http"):
                    return x
                got = first_img(x)
                if got:
                    return got
        elif isinstance(v, dict):
            got = first_img(v)
            if got:
                return got
    for k in ("videoMeta", "image_versions2", "video_versions"):
        if isinstance(r.get(k), (dict, list)):
            got = first_img(r[k])
            if got:
                return got
    cands = ((r.get("image_versions2") or {}).get("candidates") or []) \
        if isinstance(r.get("image_versions2"), dict) else []
    for c in cands:
        if isinstance(c, dict) and str(c.get("url", "")).startswith("http"):
            return c["url"]
    return None

def usernames(v):
    out = set()
    if isinstance(v, str):
        out.add(v.lower().lstrip("@"))
    elif isinstance(v, dict):
        for k in ("username", "userName", "handle", "name", "screen_name"):
            if isinstance(v.get(k), str):
                out.add(v[k].lower().lstrip("@"))
        for x in v.values():
            out |= usernames(x)
    elif isinstance(v, list):
        for x in v:
            out |= usernames(x)
    return out

def worthy_tag(r, owner):
    if owner in TAG_WHITELIST:
        return True
    if r.get("verified") or r.get("ownerVerified") or r.get("isVerified"):
        return True
    likes = r.get("likesCount") or r.get("favorites") or 0
    comments = r.get("commentsCount") or r.get("replies") or 0
    views = r.get("videoViewCount") or r.get("videoPlayCount") or r.get("views") or 0
    return likes >= 1000 or comments >= 50 or views >= 10000

def newer_than_iso(hours=6):
    return (datetime.now(timezone.utc) - timedelta(hours=hours)) \
        .strftime("%Y-%m-%dT%H:%M:%SZ")

# ---------------------------------------------------------------- sources
def src_ig_posts(token):
    rows = apify(os.environ.get("APIFY_IG_ACTOR", "apify/instagram-scraper"),
        {"directUrls": [f"https://www.instagram.com/{h}/" for h in IG],
         "resultsType": "posts", "resultsLimit": 3,
         "onlyPostsNewerThan": newer_than_iso(12)}, token)
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        h = str(r.get("ownerUsername") or "").lower()
        url = r.get("url") or r.get("permalink")
        if url and h in IG and recent(r.get("timestamp")):
            out.append(item(IG[h], "IG 帖子", h, r.get("caption"), url,
                            r.get("timestamp"), first_img(r), all_imgs(r), all_media(r), expected_media_count(r)))
    return out, len(rows)

def src_ig_stories(token):
    rows = apify(os.environ.get("APIFY_IG_ACTOR", "apify/instagram-scraper"),
        {"directUrls": [f"https://www.instagram.com/{h}/" for h in IG],
         "resultsType": "stories", "resultsLimit": 10}, token)
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        h = str(r.get("ownerUsername") or r.get("username") or
                (r.get("owner") or {}).get("username") or
                (r.get("user") or {}).get("username") or "").lower().lstrip("@")
        if h not in IG:
            src = str(r.get("inputUrl") or r.get("url") or "").lower()
            hit = [x for x in IG if f"/{x}/" in src or f"stories/{x}/" in src]
            h = hit[0] if hit else ""
        if h not in IG:
            continue
        ts = (r.get("timestamp") or r.get("takenAt") or r.get("taken_at") or
              r.get("takenAtTimestamp") or r.get("taken_at_date") or
              r.get("createdAt"))
        if ts and not recent(ts, hours=25):
            continue
        sid = str(r.get("id") or r.get("pk") or r.get("story_pk") or
                  r.get("storyId") or "").split("_")[0]
        url = (r.get("story_permalink") or r.get("storyPermalink") or
               r.get("permalink") or "")
        if "/stories/" not in str(url):
            url = f"https://www.instagram.com/stories/{h}/{sid}" \
                if sid.isdigit() else ""
        if not url:
            continue
        text = str(r.get("caption") or r.get("text") or "").strip()
        mentions = sorted(usernames(r.get("mentions")) |
                          usernames(r.get("taggedUsers")))
        epoch = parse_ts(ts)
        when = datetime.fromtimestamp(epoch, SH).strftime("%Y-%m-%d %H:%M") \
            if epoch else ""
        who = IG[h]
        it = item(who, "IG 快拍", h, text, url, ts, first_img(r), all_imgs(r), all_media(r), expected_media_count(r))
        it["title"] = f"{who} 快拍" + (f"：{text[:40]}" if text else "")
        bits = [f"{who} 于 {when}（北京时间）发布快拍" if when
                else f"{who} 发布了新快拍"]
        if text:
            zh = translate_zh(text)
            bits.append(f"中文翻译：{zh[:300]}" if zh else text[:300])
            if zh:
                it["original"] = text[:500]
        if mentions:
            bits.append("提及 " + "、".join("@" + m for m in mentions))
        music = r.get("musicInfo") or r.get("music") or {}
        song = (music.get("songName") or music.get("title") or "") \
            if isinstance(music, dict) else ""
        if song:
            bits.append(f"配乐《{song}》")
        if r.get("videoUrl") or r.get("video_url") or \
                str(r.get("mediaType") or r.get("media_type")) in ("2", "Video", "video"):
            bits.append("视频快拍")
        it["summary"] = "；".join(bits) + "。"
        out.append(it)
    return out, len(rows)

def src_ig_mentions(token):
    targets = {a["ig"].lower(): who for who, a in ACCOUNTS if who != "Ditto"}
    rows = apify(os.environ.get("APIFY_IG_ACTOR", "apify/instagram-scraper"),
        {"directUrls": [f"https://www.instagram.com/{h}/" for h in targets],
         "resultsType": "mentions", "resultsLimit": 5,
         "onlyPostsNewerThan": newer_than_iso(12),
         "addParentData": True}, token)
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        owner = str(r.get("ownerUsername") or "").lower()
        url = r.get("url") or r.get("permalink")
        if not url or not owner or owner in IG or not recent(r.get("timestamp")):
            continue
        tagged = usernames(r.get("taggedUsers")) | usernames(r.get("mentions")) \
            | usernames(r.get("coauthors"))
        hit = [h for h in targets if h in tagged]
        if not hit:
            src = str(r.get("inputUrl") or "").lower()
            hit = [h for h in targets if f"/{h}/" in src]
        if not hit or not worthy_tag(r, owner):
            continue
        who = "MilkLove" if {"panly.v", "loverrukk"} <= set(hit) \
            else targets[hit[0]]
        it = item(who, "IG 帖子", owner, (r.get("caption") or "").strip(),
                  url, r.get("timestamp"), first_img(r), all_imgs(r), all_media(r), expected_media_count(r))
        text = (r.get("caption") or "").strip()
        it["title"] = f"@{owner} 艾特 {who}" + (f"：{text[:40]}" if text else "")
        it["source"] = f"IG 帖子 @{owner}（艾特 {'、'.join('@' + h for h in hit)}）"
        out.append(it)
    return out, len(rows)


# ------------------------------------------------- X / TikTok media resolve
def _x_token(tid):
    """Syndication token: ((id/1e15)*pi) in base36, dots/zeros stripped."""
    import math
    x = (int(tid) / 1e15) * math.pi
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    ip, frac, out = int(x), x - int(x), ""
    while ip:
        out = digits[ip % 36] + out; ip //= 36
    out = (out or "0") + "."
    for _ in range(20):
        frac *= 36; d = int(frac); out += digits[d]; frac -= d
    return re.sub(r"(0+|\.)", "", out)

def _media_from_details(details):
    out = []
    for m in details or []:
        if not isinstance(m, dict):
            continue
        poster = m.get("media_url_https") or m.get("media_url") or m.get("url")
        vi = m.get("video_info") or {}
        variants = [v for v in vi.get("variants") or []
                    if isinstance(v, dict) and _is_url(v.get("url"))
                    and ("mp4" in str(v.get("content_type") or "")
                         or ".mp4" in v["url"])]
        if variants or str(m.get("type") or "").lower() in ("video", "animated_gif"):
            out.append({"type": "video",
                        "src": pick_variant(variants) or "",
                        "poster": poster or ""})
        elif _is_url(poster):
            # pbs.twimg original size for 保存原图
            full = poster + ("&" if "?" in poster else "?") + "name=orig" \
                if "pbs.twimg.com" in poster and "name=" not in poster else poster
            out.append({"type": "image", "s": poster, "f": full})
    return out

def resolve_x_media(url):
    """Original photos/videos of an X post. The Apify X actor returns no
    media fields, so resolve free via syndication, then FxTwitter."""
    m = re.search(r"/status/(\d+)", url or "")
    if not m:
        return []
    tid = m.group(1)
    try:
        data = http_json(
            f"https://cdn.syndication.twimg.com/tweet-result?id={tid}"
            f"&lang=en&token={_x_token(tid)}",
            {"User-Agent": "Mozilla/5.0"}, timeout=8)
        media = _media_from_details(data.get("mediaDetails"))
        if media:
            return media
        photos = [{"type": "image", "s": p["url"], "f": p["url"]}
                  for p in data.get("photos") or []
                  if isinstance(p, dict) and _is_url(p.get("url"))]
        if photos:
            return photos
    except Exception as e:
        print(f"x syndication failed {tid}: {e}", file=sys.stderr)
    try:
        handle = re.search(r"x\.com/([^/]+)/status/", url).group(1)
        data = http_json(f"https://api.fxtwitter.com/{handle}/status/{tid}",
                         {"User-Agent": "Mozilla/5.0"}, timeout=8)
        fx = (data.get("tweet") or {}).get("media") or {}
        out = []
        for p in fx.get("photos") or []:
            if _is_url(p.get("url")):
                out.append({"type": "image", "s": p["url"], "f": p["url"]})
        for v in fx.get("videos") or []:
            fmts=[f for f in v.get("formats") or []
                  if isinstance(f,dict) and f.get("container")=="mp4"]
            src=pick_variant(fmts) or v.get("url")
            if _is_url(src):
                out.append({"type": "video", "src": src,
                            "poster": v.get("thumbnail_url") or ""})
        return out
    except Exception as e:
        print(f"x fxtwitter failed {tid}: {e}", file=sys.stderr)
    try:
        handle = re.search(r"x\.com/([^/]+)/status/", url).group(1)
        data = http_json(f"https://api.vxtwitter.com/{handle}/status/{tid}",
                         {"User-Agent": "Mozilla/5.0"}, timeout=8)
        out = []
        for m in data.get("media_extended") or []:
            if not isinstance(m, dict) or not _is_url(m.get("url")):
                continue
            if str(m.get("type") or "").lower() in ("video", "gif"):
                out.append({"type": "video", "src": m["url"],
                            "poster": m.get("thumbnail_url") or ""})
            else:
                out.append({"type": "image", "s": m["url"], "f": m["url"]})
        return out
    except Exception as e:
        print(f"x vxtwitter failed {tid}: {e}", file=sys.stderr)
    return []



def resolve_tiktok_media(url):
    """Original TikTok mp4 via tikwm (free); Apify downloadAddr is a
    charged add-on and often absent."""
    try:
        data = http_json("https://www.tikwm.com/api/?hd=1&url=" +
                         urllib.parse.quote(url, safe=""),
                         {"User-Agent": "Mozilla/5.0"}, timeout=25)
        d = data.get("data") or {}
        src = d.get("hdplay") or d.get("play") or d.get("wmplay")
        if _is_url(src):
            if src.startswith("/"):
                src = "https://www.tikwm.com" + src
            return [{"type": "video", "src": src,
                     "poster": d.get("origin_cover") or d.get("cover") or ""}]
        imgs = [{"type": "image", "s": u, "f": u}
                for u in d.get("images") or [] if _is_url(u)]
        return imgs
    except Exception as e:
        print(f"tiktok resolve failed {url}: {e}", file=sys.stderr)
    return []

def _playable(it):
    return any((m.get("src") or "") for m in it.get("media") or []
               if isinstance(m, dict) and m.get("type") == "video")

def _apply_media(it, media):
    media = download_media(it["url"], media)
    if not media:
        return False
    it["media"] = media
    vids = [m for m in media if m.get("type") == "video"]
    pics = [m for m in media if m.get("type") == "image"]
    if vids:
        it["videos"] = [{"src": m.get("src", ""), "poster": m.get("poster", "")}
                        for m in vids]
        it["isVideo"] = not pics
        it["mediaType"] = "video"
        if vids[0].get("poster"):
            it["poster"] = vids[0]["poster"]
            it["img"] = vids[0]["poster"]
    if pics:
        it["imgs"] = [{"s": m["s"], "f": m["f"]} for m in pics]
        it["img"] = pics[0]["s"]
    return True

def backfill_media(data, token):
    """Fill original X photos/videos + TikTok mp4 for feed items that
    lack them (manual entries, older actor rows). X resolve is free;
    TikTok goes through Apify postURLs, capped, retry after 6h."""
    state = data.setdefault("autoState", {})
    tried = state.setdefault("mediaBackfillTried", {})
    now = int(time.time())
    filled = 0
    # Localize manually synced story videos hosted on Supabase
    # (bucket mime workaround) into feed-media/ as proper mp4.
    for it in data.get("feed", []):
        media = it.get("media") or []
        if any(isinstance(m, dict) and m.get("type") == "video"
               and "supabase.co" in (m.get("src") or "")
               and (m.get("src") or "").endswith(".mp4") for m in media):
            if _apply_media(it, media):
                filled += 1
                print("localized supabase video:", it.get("url"))
    x_done = 0
    for it in data.get("feed", []):
        url = it.get("url") or ""
        if x_done >= 5:
            break
        remote_vid=any((m.get("src") or "").startswith("http")
                       for m in it.get("media") or []
                       if isinstance(m,dict) and m.get("type")=="video")
        if "/status/" in url and (not it.get("media") and not it.get("imgs")
                                  or it.get("mediaIncomplete") or remote_vid):
            if now - int(tried.get(url) or 0) < 6 * 3600:
                continue
            tried[url] = now
            x_done += 1
            got = resolve_x_media(url)
            if got and (len(got) > actual_media_count(it) or remote_vid) \
                    and _apply_media(it, got):
                filled += 1
                mark_media_completeness(it)
                print("backfilled X media:", url)
    def _remote_tt(it):
        return any((m.get("src") or "").startswith("http")
                   or (m.get("poster") or "").startswith("http")
                   for m in it.get("media") or []
                   if isinstance(m, dict) and m.get("type") == "video")
    tt = [it for it in data.get("feed", [])
          if "tiktok.com" in (it.get("url") or "")
          and (not _playable(it) or it.get("mediaIncomplete") or _remote_tt(it))
          and now - int(tried.get(it["url"]) or 0) >= 25 * 60][:3]
    for it in list(tt):
        tried[it["url"]] = now
        if _apply_media(it, resolve_tiktok_media(it["url"])):
            filled += 1
            tt.remove(it)
            print("backfilled TikTok video (tikwm):", it["url"])
    if tt and token:
        for it in tt:
            tried[it["url"]] = now
        try:
            rows = apify(os.environ.get("APIFY_TIKTOK_ACTOR",
                                        "clockworks/tiktok-scraper"),
                         {"postURLs": [it["url"] for it in tt],
                          "shouldDownloadVideos": True}, token)
            print(f"tiktok backfill rows: {len(rows)}")
            for it in tt:
                vid = re.search(r"/video/(\d+)", it["url"]).group(1)
                r = next((r for r in rows if isinstance(r, dict) and
                          vid in str(r.get("webVideoUrl") or r.get("url")
                                     or r.get("id") or "")), None)
                if r is None and len(rows) == len(tt):
                    r = rows[tt.index(it)] if isinstance(rows[tt.index(it)], dict) else None
                if r:
                    print("tiktok row keys:", sorted(r.keys())[:30],
                          "videoMeta:", bool(r.get("videoMeta")))
                if r and _apply_media(it, all_media(r)):
                    filled += 1
                    print("backfilled TikTok video:", it["url"])
        except Exception as e:
            print(f"tiktok backfill FAILED: {e}", file=sys.stderr)
    if filled:
        data["updatedAt"] = datetime.now(SH).strftime("%Y-%m-%d %H:%M 北京时间")
        prune_media(data)
    return filled

def src_x(token):
    """danek/twitter-scraper: {query, search_type, max_posts}; rows carry
    tweet_id / screen_name / text / created_at / favorites / user_info."""
    since = (datetime.now(timezone.utc) - timedelta(days=1)).strftime("%Y-%m-%d")
    q = " OR ".join([f"from:{h}" for h in XMAP] +
                    [f"@{h}" for h in list(XMAP)[:3]])
    rows = apify(os.environ.get("APIFY_X_ACTOR", "danek/twitter-scraper"),
        {"query": f"({q}) -filter:replies since:{since}",
         "search_type": "Latest", "max_posts": 20}, token)
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        author = r.get("author") or r.get("user") or r.get("user_info") or {}
        h = str(r.get("screen_name") or author.get("screen_name") or
                author.get("userName") or author.get("username") or
                r.get("authorUsername") or r.get("username") or "") \
            .lower().lstrip("@")
        ts = r.get("created_at") or r.get("createdAt") or r.get("timestamp") \
            or r.get("date")
        if not h or not recent(ts):
            continue
        if r.get("is_reply") or r.get("in_reply_to_status_id") or \
                r.get("in_reply_to"):
            continue
        tid = str(r.get("tweet_id") or r.get("id") or r.get("id_str") or
                  r.get("tweetId") or "")
        url = r.get("url") or r.get("twitterUrl") or \
            (f"https://x.com/{h}/status/{tid}" if tid else "")
        if not url or "/status/" not in str(url):
            continue
        text = str(r.get("text") or r.get("full_text") or
                   r.get("content") or "").strip()
        if h in XMAP:
            out.append(item(XMAP[h], "X", h, text, url, ts, first_img(r),
                            all_imgs(r), all_media(r) or resolve_x_media(url), expected_media_count(r)))
            continue
        if not worthy_tag(r, h):
            continue
        hit = [x for x in list(XMAP)[:3] if f"@{x}" in text.lower()]
        if not hit:
            continue
        who = "MilkLove" if {"panlyyy", "loverrukk"} <= set(hit) \
            else XMAP[hit[0]]
        it = item(who, "X", h, text, url, ts, first_img(r), all_imgs(r), all_media(r) or resolve_x_media(url), expected_media_count(r))
        it["title"] = f"@{h} 艾特 {who}" + (f"：{text[:40]}" if text else "")
        it["source"] = f"X @{h}（艾特 {'、'.join('@' + x for x in hit)}）"
        out.append(it)
    return out, len(rows)

def src_tiktok(token, backfill=False):
    # backfill (Kim 2026-12-24: TikTok 历史能补的都补): one-off deeper
    # pull, 12 latest per account regardless of age; merge dedupes by URL
    # and sorts by ts, so old videos land in date order, not on top.
    rows = apify(os.environ.get("APIFY_TIKTOK_ACTOR", "clockworks/tiktok-scraper"),
        {"profiles": list(TT), "resultsPerPage": 12 if backfill else 2,
         "profileSorting": "latest", "excludePinnedPosts": True,
         # downloadAddr only exists with this on (charged add-on)
         "shouldDownloadVideos": True}, token)
    out = []
    for r in rows:
        if not isinstance(r, dict):
            continue
        h = str((r.get("authorMeta") or {}).get("name") or "").lower()
        url = r.get("webVideoUrl") or r.get("url")
        ts = r.get("createTimeISO") or r.get("createTime")
        if url and h in TT and (backfill or recent(ts)):
            media = all_media(r)
            if not any(m.get("src") for m in media if m.get("type") == "video"):
                media = resolve_tiktok_media(url) or media
            it = item(TT[h], "TikTok", h,
                      r.get("text") or r.get("desc"), url, ts,
                      first_img(r), all_imgs(r), media, expected_media_count(r))
            if not recent(ts):
                it["title"] = it["title"].replace("TikTok 新动态", "TikTok")
            out.append(it)
    return out, len(rows)

# ---------------------------------------------------------------- git sync
def git(*args):
    return subprocess.run(["git", "-C", ROOT, *args],
                          capture_output=True, text=True)

def _url_key(it):
    return (it.get("url") or "").split("?")[0].rstrip("/")

def _merge_data(remote, local):
    """Semantic union for concurrent manual syncs.

    A plain git rebase of data.json can silently drop a manual entry or
    its media when an auto run started from an older checkout (observed
    2026-12-25: Love 14:03 story and 13:05 video were overwritten by
    heartbeat commits). Remote (newer manual) text wins; local auto items
    are unioned in by URL and may only upgrade media completeness.
    """
    out = copy.deepcopy(remote)
    feed = out.get("feed", [])
    by_url = {_url_key(i): i for i in feed if _url_key(i)}
    for it in local.get("feed", []):
        key = _url_key(it)
        if not key:
            continue
        old = by_url.get(key)
        if old is None:
            feed.append(copy.deepcopy(it)); by_url[key] = feed[-1]; continue
        if old.get("mediaLocked"):
            continue
        local_media = actual_media_count(it); remote_media = actual_media_count(old)
        if local_media > remote_media or (old.get("mediaIncomplete")
                                          and not it.get("mediaIncomplete")
                                          and local_media >= remote_media):
            for field in ("media", "imgs", "videos", "img", "isVideo",
                          "mediaExpected"):
                if field in it:
                    old[field] = copy.deepcopy(it[field])
            if not it.get("mediaIncomplete"):
                old.pop("mediaIncomplete", None); old.pop("mediaMissing", None)
    def _key(i):
        return i.get("ts") or parse_ts(i.get("date")) or 0
    out["feed"] = sorted(feed, key=_key, reverse=True)  # never cap-truncate history
    for k, v in local.items():
        if k not in out and k not in ("feed", "autoState", "updatedAt"):
            out[k] = copy.deepcopy(v)
    state = out.setdefault("autoState", {})
    state.update(copy.deepcopy(local.get("autoState", {})))
    incomplete = [{"url": i.get("url"), "expected": i.get("mediaExpected"),
                   "missing": i.get("mediaMissing")}
                  for i in out["feed"] if i.get("mediaIncomplete")]
    if incomplete:
        state["mediaIncomplete"] = incomplete
    else:
        state.pop("mediaIncomplete", None)
    out["updatedAt"] = max(str(remote.get("updatedAt") or ""),
                           str(local.get("updatedAt") or ""))
    return out

def _is_ancestor(a, b):
    return git("merge-base", "--is-ancestor", a, b).returncode == 0

def commit_push(message):
    """Commit data.json and push. Only inside GitHub Actions.

    If a manual sync landed while this run was fetching, semantically
    merge with origin/main instead of rebasing data.json as text, so
    manual entries/media are never overwritten by a stale heartbeat.
    Returns the merged data dict when a merge happened (caller must
    adopt it), else None.
    """
    if not os.environ.get("GITHUB_ACTIONS"):
        return None
    git("config", "user.name", "github-actions[bot]")
    git("config", "user.email",
        "41898282+github-actions[bot]@users.noreply.github.com")
    merged = None
    for attempt in range(3):
        git("fetch", "origin", "main")
        head = git("rev-parse", "HEAD").stdout.strip()
        origin = git("rev-parse", "origin/main").stdout.strip()
        if origin and head and origin != head and not _is_ancestor(origin, head):
            try:
                local = json.load(open(DATA, encoding="utf-8"))
            except Exception:
                local = {}
            shown = git("show", "origin/main:data.json")
            try:
                remote = json.loads(shown.stdout)
            except Exception:
                remote = {}
            merged = _merge_data(remote, local)
            media_dir = os.path.join(ROOT, "feed-media")
            stash = None
            if os.path.isdir(media_dir):
                stash = tempfile.mkdtemp(prefix="feed-media-")
                shutil.copytree(media_dir, os.path.join(stash, "feed-media"))
            git("reset", "--hard", "origin/main")
            if stash:
                shutil.copytree(os.path.join(stash, "feed-media"), media_dir,
                                dirs_exist_ok=True)
                shutil.rmtree(stash, ignore_errors=True)
            prune_media(merged)
            save(merged)
            print("merged with newer origin/main before push", file=sys.stderr)
        if not git("status", "--porcelain", "--", "data.json",
                   "feed-media").stdout.strip():
            return merged
        git("add", "-A", "--", "data.json", "feed-media")
        if git("commit", "-m", message).returncode != 0:
            print("git commit failed", file=sys.stderr)
            return merged
        if git("push").returncode == 0:
            print("pushed:", message)
            return merged
        print(f"push rejected (attempt {attempt + 1}); merging origin",
              file=sys.stderr)
    print("git push failed after semantic merge retries", file=sys.stderr)
    return merged

# ---------------------------------------------------------------- main
def merge(data, fresh):
    feed = data.get("feed", [])
    by_url = {(i.get("url") or "").split("?")[0].rstrip("/"): i for i in feed}
    backfilled = 0
    for i in fresh:
        old = by_url.get(i["url"].split("?")[0].rstrip("/"))
        if old is None:
            continue
        if i.get("media") and (not old.get("media")
                               or len(i["media"]) > actual_media_count(old)
                               or (i.get("videos") and not _playable(old))):
            old["media"] = i["media"]
            if i.get("videos"):
                old["videos"] = i["videos"]
                old["isVideo"] = i.get("isVideo", False)
            if i.get("imgs"):
                old["imgs"] = i["imgs"]
                old["img"] = i["imgs"][0]["s"]
            elif old.get("isVideo"):
                old.pop("imgs", None)  # cover was a video poster, not a photo
            backfilled += 1
        elif i.get("imgs") and not old.get("imgs") and not old.get("isVideo"):
            old["imgs"] = i["imgs"]
            old["img"] = i["imgs"][0]["s"]
            backfilled += 1
        elif i.get("img") and not old.get("img"):
            old["img"] = i["img"]
            backfilled += 1
        if mark_media_completeness(old, i.get("mediaExpected")
                                   or old.get("mediaExpected")):
            backfilled += 1
        # Earlier run stored raw foreign text (translation failed then):
        # now that translation succeeded, swap in Chinese + original.
        if i.get("original") and not old.get("original") and \
                has_foreign(old.get("summary") or ""):
            old["summary"] = i["summary"]
            old["original"] = i["original"]
            if has_foreign(old.get("title") or ""):
                old["title"] = i["title"]
            backfilled += 1
    new, seen = [], set(by_url)
    for i in sorted(fresh, key=lambda x: x.get("ts") or 0, reverse=True):
        key = i["url"].split("?")[0].rstrip("/")
        if key not in seen:
            seen.add(key)
            new.append(i)
    if new or backfilled:
        # Sort by publish time (backfilled history must not jump on top
        # or push recent items out); cap raised for history backfill.
        def _key(i):
            return i.get("ts") or parse_ts(i.get("date")) or 0
        data["feed"] = sorted(new + feed, key=_key, reverse=True)
        data["updatedAt"] = datetime.now(SH).strftime("%Y-%m-%d %H:%M 北京时间")
        prune_media(data)
    return new, backfilled

def prune_media(data):
    """Delete feed-media folders no longer referenced by the feed."""
    base = os.path.join(ROOT, "feed-media")
    if not os.path.isdir(base):
        return
    keep = set()
    for it in data.get("feed", []):
        refs = list(it.get("imgs") or []) + list(it.get("media") or []) \
            + list(it.get("videos") or [])
        for im in refs:
            f = (im.get("f") or im.get("src")) if isinstance(im, dict) else im
            if isinstance(f, str) and f.startswith("feed-media/"):
                keep.add(f.split("/")[1])
    for name in os.listdir(base):
        if name not in keep:
            shutil.rmtree(os.path.join(base, name), ignore_errors=True)
            print(f"pruned feed-media/{name}")

def save(data):
    with open(DATA, "w", encoding="utf-8") as f:
        json.dump(data, f, ensure_ascii=False, indent=2)

def main():
    token = os.environ.get("APIFY_TOKEN")
    if not token:
        print("APIFY_TOKEN not set; nothing to do", file=sys.stderr)
        sys.exit(1)
    with open(DATA, encoding="utf-8") as f:
        data = json.load(f)
    state = data.setdefault("autoState", {})
    now = int(time.time())
    # (name, fn, due interval seconds or None=every run, critical)
    plan = [
        ("IG posts", src_ig_posts, None, True),
        ("IG stories", src_ig_stories, None, False),
        ("X", src_x, None, False),
        ("IG mentions", src_ig_mentions, 25 * 60, False),
        ("TikTok", src_tiktok, 12 * 60, False),
    ]
    if os.environ.get("FEED_FAST"):
        plan = plan[:2]
    failures = []
    for name, fn, interval, critical in plan:
        key = name.lower().replace(" ", "_")
        tt_backfill = name == "TikTok" and not state.get("ttBackfill20261224")
        if interval and now - int(state.get(key) or 0) < interval \
                and not os.environ.get("FORCE_ALL") and not tt_backfill:
            print(f"{name}: not due yet, skip")
            continue
        try:
            items, rows = fn(token, True) if tt_backfill else fn(token)
            if tt_backfill:
                state["ttBackfill20261224"] = int(time.time())
        except Exception as e:
            print(f"{name} FAILED: {e}", file=sys.stderr)
            failures.append(name)
            if critical:  # one retry for the core source
                try:
                    items, rows = fn(token)
                    failures.remove(name)
                    print(f"{name}: retry ok")
                except Exception as e2:
                    print(f"{name} retry FAILED: {e2}", file=sys.stderr)
                    continue
            else:
                continue
        state[key] = int(time.time())
        state["lastCheck"] = datetime.now(SH).strftime("%Y-%m-%d %H:%M:%S 北京时间")
        state["lastSource"] = name
        new, backfilled = merge(data, items)
        print(f"{name}: {rows} rows, {len(items)} recent, "
              f"{len(new)} new, {backfilled} images backfilled")
        for i in new:
            print("NEW:", i["source"], i["url"])
        save(data)
        merged = commit_push(f"auto: update feed ({name})" if new
                             else "auto: heartbeat")
        if merged is not None:
            data = merged; state = data.setdefault("autoState", {})
    # Final heartbeat so a run with every source skipped/failed still leaves
    # evidence; failure exit code AFTER pushes so the run turns red as alarm
    # without discarding fetched items.
    try:
        filled = backfill_media(data, token)
        print(f"media backfill: {filled} items filled")
        if filled:
            save(data)
            merged = commit_push("auto: backfill X/TikTok original media")
            if merged is not None:
                data = merged; state = data.setdefault("autoState", {})
    except Exception as e:
        print(f"media backfill FAILED: {e}", file=sys.stderr)
    incomplete = audit_feed(data)
    if incomplete:
        print(f"media incomplete: {len(incomplete)} item(s) still missing "
              f"media, will keep backfilling", file=sys.stderr)
    state["lastCheck"] = datetime.now(SH).strftime("%Y-%m-%d %H:%M:%S 北京时间")
    state["lastFailures"] = failures
    save(data)
    merged = commit_push("auto: heartbeat")
    if merged is not None:
        data = merged; state = data.setdefault("autoState", {})
    if failures:
        print("failed sources:", ", ".join(failures), file=sys.stderr)
    sys.exit(1 if "IG posts" in failures else 0)

if __name__ == "__main__":
    if "--audit" in sys.argv:
        with open(DATA, encoding="utf-8") as f:
            _data = json.load(f)
        _inc = audit_feed(_data)
        save(_data)
        for _it in _inc:
            print(f"INCOMPLETE {_it.get('date')} {_it.get('title')} "
                  f"{actual_media_count(_it)}/{_it.get('mediaExpected')} "
                  f"missing {_it.get('mediaMissing')} {_it.get('url')}")
        print(f"audit: {len(_data.get('feed', []))} feed items, "
              f"{len(_inc)} incomplete")
    else:
        main()
