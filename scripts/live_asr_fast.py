#!/usr/bin/env python3
"""Fast server-side live ASR for MilkLove diary (v31).

Streaming: ffmpeg raw PCM pipe -> ring buffer -> every HOP sec transcribe
last WIN sec (overlapping) with faster-whisper base int8, emit only the
new suffix vs previous window, upload async over a keep-alive connection.
Target: phrase-end -> diary row < ~4s (hop<=1.5 + asr~1 + upload/poll ~1),
excluding YouTube HLS/player latency which affects picture too.
Usage: live_asr_fast.py <youtube_url> [--hop 1.5] [--win 4]
Run with ~/workspace/transcripts/venv/bin/python, YTDLP env for yt-dlp.
"""
import difflib, json, os, queue, re, subprocess, sys, urllib.request
import threading, time, uuid
import numpy as np
from faster_whisper import WhisperModel

SB_HOST = "sumdpncdeudpripkuwcu.supabase.co"
KEY = "sb_publishable_ET7iOvcbMGLVYdC0XoGu8Q_S0ARFLFP"
SR = 16000

def audio_url(url):
    ytdlp = os.environ.get("YTDLP", "yt-dlp")
    out = subprocess.check_output([ytdlp, "--no-warnings", "-g", "-f", "ba/b", url], timeout=60)
    return out.decode().splitlines()[0].strip()

class Uploader(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.q = queue.Queue(maxsize=20)
        self.conn = None
    def put(self, note):
        try: self.q.put_nowait(note)
        except queue.Full: print("upload queue full, drop", flush=True)
    def run(self):
        while True:
            note = self.q.get()
            t0 = time.time()
            body = json.dumps({"name": "live-tr", "note": note[:140],
                               "image_path": "live-translations.jpg",
                               "delete_token": str(uuid.uuid4())}).encode()
            for attempt in range(3):
                try:
                    req = urllib.request.Request(
                        f"https://{SB_HOST}/rest/v1/merch_posts", data=body, method="POST",
                        headers={"apikey": KEY, "Authorization": f"Bearer {KEY}",
                                 "Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=8) as r:
                        print(time.strftime("%H:%M:%S"), "upload", r.status,
                              f"{(time.time()-t0)*1000:.0f}ms", note[:50], flush=True)
                    break
                except Exception as e:
                    print("upload retry", attempt, repr(e), flush=True)
                    time.sleep(0.3)

def norm(s):
    return re.sub(r"[\s\.\,\!\?\…]+", "", s or "")

def new_suffix(prev, curr):
    """Text in curr after the longest match with prev's tail."""
    if not prev:
        return curr
    tail = prev[-80:]
    head = curr[:max(20, len(curr) * 2 // 3)]
    m = difflib.SequenceMatcher(None, tail, head, autojunk=False).find_longest_match(0, len(tail), 0, len(head))
    if m.size >= 4 and m.b <= 10:
        return curr[m.b + m.size:]
    # exact prefix overlap fallback
    for k in range(min(len(prev), len(curr)), 3, -1):
        if prev[-k:] == curr[:k]:
            return curr[k:]
    return curr  # window jumped a whole HLS segment; emit it

def repetitive(s):
    if len(s) < 8:
        return True
    for n in (2, 3, 4):
        grams = [s[i:i+n] for i in range(0, len(s)-n+1, n)]
        if grams and max(grams.count(g) for g in set(grams)) >= max(4, len(grams)//2):
            return True
    return False

def main():
    url = sys.argv[1]
    hop = float(sys.argv[sys.argv.index("--hop") + 1]) if "--hop" in sys.argv else 1.5
    win = float(sys.argv[sys.argv.index("--win") + 1]) if "--win" in sys.argv else 4.0
    model = WhisperModel("base", device="cpu", compute_type="int8", cpu_threads=4)
    up = Uploader(); up.start()
    print(f"model ready hop={hop} win={win}", flush=True)
    while True:
        try:
            src = audio_url(url)
            print("audio src ok", time.strftime("%H:%M:%S"), flush=True)
            ff = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-fflags", "nobuffer",
                                   "-flags", "low_delay", "-live_start_index", "-1",
                                   "-i", src, "-vn", "-ar", str(SR), "-ac", "1",
                                   "-f", "s16le", "-"],
                                  stdout=subprocess.PIPE)
            buf = bytearray(); lock = threading.Lock(); alive = [True]; received = [0]
            def reader():
                while True:
                    chunk = ff.stdout.read(4096)
                    if not chunk:
                        alive[0] = False; return
                    with lock:
                        received[0] += len(chunk); buf.extend(chunk)
                        keep = int(SR * (win + 3)) * 2
                        if len(buf) > keep:
                            del buf[:len(buf) - keep]
            threading.Thread(target=reader, daemon=True).start()
            prev = ""; next_t = time.time() + win; last_recv = -1; last_emit = ""
            while alive[0] and ff.poll() is None:
                wait = next_t - time.time()
                if wait > 0:
                    time.sleep(min(wait, 0.2)); continue
                next_t = time.time() + hop  # skip missed hops, never queue stale audio
                with lock:
                    if received[0] == last_recv:
                        continue  # HLS segment not arrived yet; same audio
                    last_recv = received[0]
                    raw = bytes(buf[-int(SR * win) * 2:])
                if len(raw) < SR * 2:
                    continue
                a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
                if float(np.sqrt(np.mean(a * a))) < 0.004:  # silence
                    continue
                t0 = time.time()
                segs, _ = model.transcribe(a, language="th", beam_size=1,
                    condition_on_previous_text=False, without_timestamps=True,
                    temperature=0, no_speech_threshold=0.6,
                    repetition_penalty=1.15, no_repeat_ngram_size=3,
                    max_new_tokens=56)
                curr = norm(" ".join(s.text.strip() for s in segs))
                asr = time.time() - t0
                fresh = new_suffix(prev, curr)
                print(time.strftime("%H:%M:%S"), f"asr {asr:.2f}s win={curr[:60]} new={fresh[:60]}", flush=True)
                if curr:
                    prev = curr
                if fresh and not repetitive(fresh) and fresh != last_emit and fresh not in last_emit:
                    last_emit = fresh
                    up.put(fresh)
            print("ffmpeg exited", ff.returncode, "restarting", flush=True)
            try: ff.kill()
            except Exception: pass
        except Exception as e:
            print("round fail", repr(e), flush=True)
        time.sleep(2)

if __name__ == "__main__":
    main()
