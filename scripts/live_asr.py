#!/usr/bin/env python3
"""Server-side live ASR: 15s audio chunks -> faster-whisper base (th) -> Supabase live-tr rows.
Diary translates th->zh on device in parallel. Delay ~ chunk15 + asr~6 + poll5 < 30s.
Usage: live_asr.py <youtube_url> [--chunk 15]
Run with ~/workspace/transcripts/venv/bin/python, YTDLP env for yt-dlp path.
"""
import http.client, json, os, subprocess, sys, time, urllib.request, uuid, wave
import numpy as np
from faster_whisper import WhisperModel

SB = "https://sumdpncdeudpripkuwcu.supabase.co"
KEY = "sb_publishable_ET7iOvcbMGLVYdC0XoGu8Q_S0ARFLFP"
SEG = "/tmp/live-segs"

def audio_url(url):
    ytdlp = os.environ.get("YTDLP", "yt-dlp")
    out = subprocess.check_output([ytdlp, "--no-warnings", "-g", "-f", "ba/b", url], timeout=60)
    return out.decode().splitlines()[0].strip()

def upload(note):
    note = note.strip()[:140]
    if len(note) < 4:
        return
    body = json.dumps({"name": "live-tr", "note": note,
                       "image_path": "live-translations.jpg",
                       "delete_token": str(uuid.uuid4())}).encode()
    req = urllib.request.Request(f"{SB}/rest/v1/merch_posts", data=body, method="POST",
        headers={"apikey": KEY, "Authorization": f"Bearer {KEY}", "Content-Type": "application/json"})
    for i in range(3):
        try:
            with urllib.request.urlopen(req, timeout=10) as r:
                print(time.strftime("%H:%M:%S"), "upload", r.status, note[:60], flush=True)
            return
        except Exception as e:
            print("upload retry", i, repr(e), flush=True); time.sleep(0.5)

def main():
    url = sys.argv[1]
    chunk = float(sys.argv[sys.argv.index("--chunk") + 1]) if "--chunk" in sys.argv else 5
    os.makedirs(SEG, exist_ok=True)
    for f in os.listdir(SEG):
        os.remove(os.path.join(SEG, f))
    model = WhisperModel("base", device="cpu", compute_type="int8", cpu_threads=4)
    print("model ready, chunk", chunk, flush=True)
    while True:
        try:
            src = audio_url(url)
            print("audio src ok", flush=True)
            ff = subprocess.Popen(["ffmpeg", "-y", "-v", "error", "-fflags", "nobuffer", "-flags", "low_delay", "-live_start_index", "-2", "-i", src, "-vn",
                                   "-ar", "16000", "-ac", "1", "-f", "segment",
                                   "-segment_time", str(chunk),
                                   os.path.join(SEG, "seg%05d.wav")])
            done = set()
            while ff.poll() is None:
                files = sorted(f for f in os.listdir(SEG) if f.endswith(".wav"))
                # last file is still being written; process all but last
                for f in files[:-1]:
                    if f in done:
                        continue
                    done.add(f)
                    path = os.path.join(SEG, f)
                    try:
                        w = wave.open(path)
                        a = np.frombuffer(w.readframes(w.getnframes()), dtype=np.int16).astype(np.float32) / 32768
                        t0 = time.time()
                        segs, _ = model.transcribe(a, language="th", beam_size=1,
                            condition_on_previous_text=False, without_timestamps=True, vad_filter=False, no_speech_threshold=0.0,
                            log_prob_threshold=-10, compression_ratio_threshold=10, temperature=0)
                        text = " ".join(s.text.strip() for s in segs).strip()
                        print(f, "asr", round(time.time() - t0, 1), "s:", text[:80], flush=True)
                        toks = text.split()
                        if text and len(set(toks)) >= max(3, len(toks) // 4):
                            upload(text)
                        elif text:
                            print("skip repetitive hallucination", flush=True)
                    except Exception as e:
                        print("seg fail", f, repr(e), flush=True)
                    finally:
                        try: os.remove(path)
                        except OSError: pass
                time.sleep(0.2)
            print("ffmpeg exited", ff.returncode, "restarting", flush=True)
        except Exception as e:
            print("round fail", repr(e), flush=True)
        time.sleep(3)

if __name__ == "__main__":
    main()
