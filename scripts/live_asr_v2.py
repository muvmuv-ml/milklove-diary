#!/usr/bin/env python3
"""Server live ASR v2 for MilkLove diary.

Fixes vs v1 (live_asr_fast.py):
- Every row is JSON with a session id + video id; frontend only shows the
  current session, so old test-stream rows never mix into a new live.
- Whole sentences only: emit complete Whisper segments (with timestamps)
  that ended >=1.2s before the window edge; never emit suffix fragments.
- Each row carries spoken_at (estimated wall-clock time the segment ended,
  HLS lag subtracted); frontend displays that time and holds rows for an
  alignment delay so text matches the embedded player picture.
Usage: live_asr_v2.py <youtube_url> --session <id> [--model path] [--lag 8]
Run with ~/workspace/transcripts/venv/bin/python.
"""
import json, os, queue, re, subprocess, sys, threading, time, urllib.request, uuid
import numpy as np
from faster_whisper import WhisperModel

SB_HOST = "sumdpncdeudpripkuwcu.supabase.co"
KEY = "sb_publishable_ET7iOvcbMGLVYdC0XoGu8Q_S0ARFLFP"
SR = 16000
WIN = 8.0      # analysis window seconds
HOP = 3.0       # step seconds
EDGE = 1.2      # segment must end this far before window edge = complete

def arg(name, default=None):
    return sys.argv[sys.argv.index(name) + 1] if name in sys.argv else default

def audio_url(url):
    ytdlp = os.environ.get("YTDLP", os.path.expanduser("~/workspace/transcripts/venv/bin/yt-dlp"))
    out = subprocess.check_output([ytdlp, "--no-warnings", "-g", "-f", "ba/b", url], timeout=60)
    return out.decode().splitlines()[0].strip()

class Uploader(threading.Thread):
    def __init__(self):
        super().__init__(daemon=True)
        self.q = queue.Queue(maxsize=30)
    def put(self, payload):
        try: self.q.put_nowait(payload)
        except queue.Full: print("upload queue full, drop", flush=True)
    def run(self):
        while True:
            payload = self.q.get()
            note = payload if isinstance(payload, str) else json.dumps(payload, ensure_ascii=False)
            body = json.dumps({"name": "live-tr", "note": note[:900],
                               "image_path": "live-translations.jpg",
                               "delete_token": str(uuid.uuid4())}).encode()
            for attempt in range(3):
                try:
                    req = urllib.request.Request(
                        f"https://{SB_HOST}/rest/v1/merch_posts", data=body, method="POST",
                        headers={"apikey": KEY, "Authorization": f"Bearer {KEY}",
                                 "Content-Type": "application/json"})
                    with urllib.request.urlopen(req, timeout=8) as r:
                        print(time.strftime("%H:%M:%S"), "upload", r.status, note[:60], flush=True)
                    break
                except Exception as e:
                    print("upload retry", attempt, repr(e), flush=True)
                    time.sleep(0.4)

def clean(s):
    return re.sub(r"\s+", " ", (s or "")).strip()

def normkey(s):
    return re.sub(r"[\s\.\,\!\?\…ฯๆ]+", "", s or "")

def repetitive(s):
    t = normkey(s)
    if len(t) < 8:
        return True
    for n in (2, 3, 4):
        grams = [t[i:i+n] for i in range(0, len(t)-n+1, n)]
        if grams and max(grams.count(g) for g in set(grams)) >= max(4, len(grams)//2):
            return True
    return False

def main():
    url = sys.argv[1]
    session = arg("--session", "s" + time.strftime("%Y%m%d%H%M%S"))
    video = arg("--video", url)
    lag = float(arg("--lag", "8"))          # HLS segment lag behind wall clock
    mname = arg("--model", os.path.expanduser("~/workspace/models/fw-small"))
    model = WhisperModel(mname, device="cpu", compute_type="int8", cpu_threads=4)
    up = Uploader(); up.start()
    print(f"v2 ready session={session} model={mname} win={WIN} hop={HOP} lag={lag}", flush=True)
    emitted = {}   # normkey -> spoken_at epoch, dedupe overlapping windows
    while True:
        try:
            src = audio_url(url)
            print("audio src ok", time.strftime("%H:%M:%S"), flush=True)
            ff = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-fflags", "nobuffer",
                                   "-flags", "low_delay", "-live_start_index", "-1",
                                   "-i", src, "-vn", "-ar", str(SR), "-ac", "1",
                                   "-f", "s16le", "-"], stdout=subprocess.PIPE)
            buf = bytearray(); lock = threading.Lock(); alive = [True]
            received = [0]; first_wall = [None]
            def reader():
                while True:
                    chunk = ff.stdout.read(4096)
                    if not chunk:
                        alive[0] = False; return
                    with lock:
                        if first_wall[0] is None:
                            first_wall[0] = time.time()
                        received[0] += len(chunk); buf.extend(chunk)
                        keep = int(SR * (WIN + 4)) * 2
                        if len(buf) > keep:
                            del buf[:len(buf) - keep]
            threading.Thread(target=reader, daemon=True).start()
            next_t = time.time() + WIN; last_recv = -1
            while alive[0] and ff.poll() is None:
                wait = next_t - time.time()
                if wait > 0:
                    time.sleep(min(wait, 0.2)); continue
                next_t = time.time() + HOP
                with lock:
                    if received[0] == last_recv or first_wall[0] is None:
                        continue
                    last_recv = received[0]
                    raw = bytes(buf[-int(SR * WIN) * 2:])
                    total_sec = received[0] / (SR * 2)
                    win_start_sec = total_sec - len(raw) / (SR * 2)
                    base_wall = first_wall[0] - lag   # wall time of audio t=0
                if len(raw) < SR * 2 * 4:
                    continue
                a = np.frombuffer(raw, dtype=np.int16).astype(np.float32) / 32768
                if float(np.sqrt(np.mean(a * a))) < 0.004:
                    continue
                t0 = time.time()
                segs, _ = model.transcribe(a, language="th", beam_size=1,
                    condition_on_previous_text=False, without_timestamps=False,
                    temperature=0, no_speech_threshold=0.5, vad_filter=True,
                    vad_parameters={"min_silence_duration_ms": 400},
                    initial_prompt="GMMTV LIVE HOUSE เมอร์รี่คริสต์มาส แฮปปี้ นิวเยียร์ มัฟมัฟ เต ตะวัน จูเนียร์ โพลคาซาน เพิร์มพูน โทมาโฟกซ์ เวสลีย์ โดมิอา",
                    repetition_penalty=1.15, no_repeat_ngram_size=3,
                    max_new_tokens=64)
                now = time.time()
                for s in segs:
                    text = clean(s.text)
                    if s.end > WIN - EDGE:
                        continue            # may still be speaking; wait next window
                    if len(normkey(text)) < 6 or repetitive(text):
                        continue
                    if getattr(s, "avg_logprob", 0) < -1.1 or getattr(s, "no_speech_prob", 0) > 0.6:
                        continue
                    spoken = base_wall + win_start_sec + s.end
                    if spoken > now - 1:
                        spoken = now - 1
                    key = normkey(text)
                    if key in emitted and abs(emitted[key] - spoken) < 20:
                        continue            # same sentence seen in overlap window
                    # near-duplicate of a recent sentence (re-recognition jitter)
                    if any(key in k or k in key for k, t in emitted.items() if now - t < 25):
                        continue
                    emitted[key] = spoken
                    print(time.strftime("%H:%M:%S"), f"asr {time.time()-t0:.1f}s",
                          "spoken", time.strftime("%H:%M:%S", time.localtime(spoken)),
                          text[:70], flush=True)
                    # compact row (merch_posts.note check is <=140 chars):
                    # 2|<session>|<spoken_epoch_sec>|<thai sentence>
                    row = f"2|{session}|{int(spoken)}|{text}"
                    if len(row) <= 140:
                        up.put(row)
                    else:
                        print("skip overlong sentence", len(row), text[:50], flush=True)
                # prune dedupe memory
                for k in [k for k, t in emitted.items() if now - t > 300]:
                    del emitted[k]
            print("ffmpeg exited", ff.returncode, "restarting", flush=True)
            try: ff.kill()
            except Exception: pass
        except Exception as e:
            print("round fail", repr(e), flush=True)
        time.sleep(2)

if __name__ == "__main__":
    main()
