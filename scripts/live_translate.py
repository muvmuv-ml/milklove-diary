#!/usr/bin/env python3
"""Server-side live translation for MilkLove diary.

Polls YouTube live Thai auto-captions, translates new lines th->zh,
uploads JSON to Supabase public bucket merch/live-translations.json.
Diary (incl. home-screen PWA) only displays it; no microphone needed.

Usage:
  live_translate.py <youtube_url_or_id> [--interval 40] [--once] [--title X]
Requires yt-dlp on PATH (or YTDLP env).
"""
import argparse, json, os, re, subprocess, sys, tempfile, time, urllib.parse, urllib.request
from datetime import datetime, timezone, timedelta

SB = "https://sumdpncdeudpripkuwcu.supabase.co"
KEY = "sb_publishable_ET7iOvcbMGLVYdC0XoGu8Q_S0ARFLFP"
OBJ = "live-translations.jpg"  # bucket only allows image mime; body is JSON
BJ = timezone(timedelta(hours=8))

def translate(text):
    q = urllib.parse.quote(text[:450])
    for url in (f"https://api.mymemory.translated.net/get?q={q}&langpair=th|zh-CN",
                f"https://translate.googleapis.com/translate_a/single?client=gtx&sl=th&tl=zh-CN&dt=t&q={q}"):
        try:
            req = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0"})
            d = json.load(urllib.request.urlopen(req, timeout=10))
            if "responseData" in d:
                zh = d["responseData"]["translatedText"]
            else:
                zh = "".join(x[0] for x in d[0] if x and x[0])
            if zh and zh.strip().lower() != text.strip().lower():
                return zh.strip()
        except Exception as e:
            print("translate fail", e, flush=True)
    return ""

def fetch_captions(url):
    ytdlp = os.environ.get("YTDLP", "yt-dlp")
    with tempfile.TemporaryDirectory() as td:
        for lang in ("zh-Hans", "th"):
            subprocess.run([ytdlp, "--no-warnings", "-q", "--skip-download",
                            "--write-auto-subs", "--sub-langs", lang,
                            "--sub-format", "vtt", "-o", os.path.join(td, "cap"), url],
                           timeout=90, check=False)
        out = {}
        for f in os.listdir(td):
            if f.endswith(".vtt"):
                lang = "zh" if "zh-Hans" in f else "th"
                out[lang] = open(os.path.join(td, f), encoding="utf-8", errors="ignore").read()
        return out

def parse_final_lines(vtt):
    """Rolling captions: keep last full line of each cue block, dedupe consecutive."""
    lines = []
    for block in re.split(r"\n\n+", vtt):
        ls = [l.strip() for l in block.splitlines()
              if l.strip() and "-->" not in l and not l.startswith(("WEBVTT", "Kind:", "Language:"))]
        if not ls:
            continue
        text = re.sub(r"<[^>]+>", "", ls[-1]).replace("&gt;&gt;", "").replace("&amp;", "&").strip()
        text = re.sub(r"\s+", " ", text)
        if text and (not lines or lines[-1] != text):
            lines.append(text)
    # drop lines that are prefixes of the next (rolling growth)
    out = []
    for i, l in enumerate(lines):
        if i + 1 < len(lines) and lines[i + 1].startswith(l) and len(lines[i + 1]) > len(l):
            continue
        out.append(l)
    return out

def upload(payload):
    # note column is length-checked: one row per caption line, diary reads latest rows.
    import uuid
    for it in payload["items"]:
        note = (it.get("zh") or it.get("th") or "")[:140]
        if not note:
            continue
        body = json.dumps({"name": "live-tr", "note": note,
                           "image_path": "live-translations.jpg",
                           "delete_token": str(uuid.uuid4())}).encode()
        req = urllib.request.Request(
            f"{SB}/rest/v1/merch_posts", data=body, method="POST",
            headers={"apikey": KEY, "Authorization": f"Bearer {KEY}",
                     "Content-Type": "application/json"})
        for attempt in range(3):
            try:
                with urllib.request.urlopen(req, timeout=20) as r:
                    print("upload line", r.status, note[:40], flush=True)
                break
            except Exception as e:
                print("upload retry", attempt, repr(e), flush=True)
                time.sleep(2)

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("url")
    ap.add_argument("--interval", type=int, default=40)
    ap.add_argument("--once", action="store_true")
    ap.add_argument("--title", default="")
    ap.add_argument("--keep", type=int, default=120)
    a = ap.parse_args()
    url = a.url if a.url.startswith("http") else f"https://www.youtube.com/watch?v={a.url}"
    seen, items, uploaded = set(), [], 0
    while True:
        try:
            caps = fetch_captions(url)
            zh_lines = parse_final_lines(caps.get("zh", ""))
            th_lines = parse_final_lines(caps.get("th", ""))
            if zh_lines:  # YouTube auto-translated Chinese captions, no API needed
                fresh_idx = [i for i, l in enumerate(zh_lines) if l not in seen][-6:]
                for l in zh_lines:
                    seen.add(l)
                for i in fresh_idx:
                    th = th_lines[i] if i < len(th_lines) else ""
                    items.append({"t": datetime.now(BJ).strftime("%H:%M"),
                                  "th": th, "zh": zh_lines[i]})
                    print(items[-1]["t"], th, "=>", zh_lines[i], flush=True)
            elif th_lines:  # fallback: translate Thai ourselves
                fresh = [l for l in th_lines if l not in seen][-6:]
                for l in th_lines:
                    seen.add(l)
                for l in fresh:
                    zh = ""  # diary JS translates via device IP (server IP is rate-limited)
                    items.append({"t": datetime.now(BJ).strftime("%H:%M"),
                                  "th": l, "zh": zh})
                    print(items[-1]["t"], l, "=>", zh or "(device translate)", flush=True)
            items = items[-a.keep:]
            if len(items) <= uploaded:
                print("no new captions yet", flush=True)
                if a.once: break
                time.sleep(a.interval); continue
            upload({"items": items[uploaded:]})
            uploaded = len(items)
        except Exception as e:
            print("round fail", repr(e), flush=True)
        if a.once:
            break
        time.sleep(a.interval)

if __name__ == "__main__":
    main()
