"""Lecture capture for SlideMate: record → Parakeet transcript → Claude summary + per-slide notes with verbatim quotes."""
import base64
import json
import os
import re
import shutil
import subprocess
import threading
import time
import uuid
from datetime import date, datetime
from pathlib import Path

import config
import library as lib
import plat
import providers
import tools

HOME = Path.home()
LECTURES = config.LECTURES
ENV = config.ENV
ON_NOTES_DONE = []  # callbacks(meta) once a lecture's notes are written (flashcards hook in here)


def FFMPEG():
    return config.which("ffmpeg") or "ffmpeg"


def tools_status():
    """Recording needs ffmpeg + a speech-to-text engine (tools.py). Importing transcripts needs neither."""
    return {"ffmpeg": bool(config.which("ffmpeg")), "parakeet": bool(tools.speech_exe()),
            "install": "Settings → Lecture recording → Install"}


def audio_path(lid):
    return ldir(lid) / load_meta(lid).get("audio", "audio.webm")

_locks = {}
_caffeinate = {}  # lid -> keep-awake handle (.terminate())


def _lock(lid):
    return _locks.setdefault(lid, threading.RLock())


def ldir(lid):
    if not re.fullmatch(r"[\w-]+", lid or ""):
        raise ValueError("bad lecture id")
    return LECTURES / lid


def load_meta(lid):
    return lib._load(ldir(lid) / "meta.json", {})


def save_meta(lid, **kw):
    with _lock(lid):
        m = load_meta(lid)
        m.update(kw)
        lib._save(ldir(lid) / "meta.json", m)
        return m


def deck_info(path):
    item = next((i for i in lib.scan() if i["path"] == path), None)
    cdir = lib.course_folder_for(path)
    return {"deck": path, "deck_title": (item or {}).get("title") or Path(path).stem,
            "course": cdir.name if cdir else None, "course_dir": str(cdir) if cdir else None}


def list_for_deck(path):
    return [m for m in list_all() if m.get("deck") == path]


def list_all():
    """Every lecture on this Mac, newest first (for Settings → Lecture recording)."""
    out = []
    for d in LECTURES.iterdir():
        m = lib._load(d / "meta.json", None)
        if m and m.get("id") and m.get("status") != "deleted":
            out.append(m)
    return sorted(out, key=lambda m: m.get("started", 0), reverse=True)


# ------------------------------------------------------------------ recording


def start(path, ext="webm"):
    lid = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    ldir(lid).mkdir(parents=True)
    save_meta(lid, id=lid, **deck_info(path), date=date.today().isoformat(), started=time.time(),
              status="recording", source="recorded", seq=-1, live_offset=0.0,
              audio="audio." + ("mp4" if ext == "mp4" else "webm"))
    lib._save(ldir(lid) / "events.json", [])
    lib._save(ldir(lid) / "live.json", [])
    # Keep the computer awake while recording (lid open, screen may dim).
    _caffeinate[lid] = plat.keep_awake()
    threading.Thread(target=_live_loop, args=(lid,), daemon=True).start()
    return lid


def add_chunk(lid, seq, data):
    heartbeat(lid)
    with _lock(lid):
        m = load_meta(lid)
        if m.get("status") != "recording":
            return False
        if seq <= m.get("seq", -1):
            return True  # duplicate retry
        with open(audio_path(lid), "ab") as f:
            f.write(data)
        save_meta(lid, seq=seq, audio_bytes=audio_path(lid).stat().st_size)
    return True


def add_events(lid, events):
    with _lock(lid):
        ev = lib._load(ldir(lid) / "events.json", [])
        ev.extend(events)
        lib._save(ldir(lid) / "events.json", ev)


def _duration(path):
    try:
        out = subprocess.run([FFMPEG(), "-i", str(path), "-f", "null", "-"], capture_output=True, text=True, timeout=600, env=ENV).stderr
        t = re.findall(r"time=(\d+):(\d+):([\d.]+)", out)
        h, mnt, s = t[-1]
        return int(h) * 3600 + int(mnt) * 60 + float(s)
    except Exception:
        return 0.0


# One Parakeet run at a time: two long lectures transcribing at once can exhaust memory and crawl for hours.
TRANSCRIBE_LOCK = threading.Lock()


def transcribe(audio, offset=0.0, start_at=None, wait=True):
    """Run Parakeet on (part of) an audio file. Returns [{start, end, text}], or None if wait=False and another
    transcription is running."""
    if not TRANSCRIBE_LOCK.acquire(blocking=wait):
        return None
    try:
        return _transcribe(audio, offset, start_at)
    finally:
        TRANSCRIBE_LOCK.release()


SEGMENT = 900  # seconds: long recordings are transcribed in 15-minute pieces so memory stays small


def _transcribe(audio, offset, start_at):
    work = Path(audio).parent / f"tmp-{uuid.uuid4().hex[:6]}"
    work.mkdir()
    try:
        if not tools.speech_exe():
            raise RuntimeError("Speech-to-text isn't installed yet: " + tools_status()["install"])
        # Decode to 16 kHz mono WAV, split into pieces in the same pass. Parakeet holds a whole file in memory
        # (a 95-minute lecture took ~5 GB and crawled on a busy 16 GB Mac); 15-minute pieces stay well under 1 GB.
        cmd = [FFMPEG(), "-loglevel", "error", "-y"]
        if start_at:
            cmd += ["-ss", f"{start_at:.2f}"]
        cmd += ["-i", str(audio), "-ar", "16000", "-ac", "1", "-f", "segment", "-segment_time", str(SEGMENT),
                str(work / "seg%03d.wav")]
        subprocess.run(cmd, check=True, timeout=1800, env=ENV)
        segs = sorted(work.glob("seg*.wav"))
        # One speech-to-text process for all pieces, so the model loads once.
        subprocess.run(tools.speech_cmd(segs, work), check=True, capture_output=True, timeout=7200, env=ENV)
        out = []
        for i, seg in enumerate(segs):
            data = json.loads(seg.with_suffix(".json").read_text(encoding="utf-8"))
            base = offset + i * SEGMENT
            out += [{"start": round(x["start"] + base, 2), "end": round(x["end"] + base, 2), "text": x["text"]}
                    for x in tools.speech_sentences(data)]
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def _live_loop(lid):
    """While recording, transcribe new audio every ~45s so a live transcript is visible."""
    while True:
        time.sleep(20)
        m = load_meta(lid)
        if m.get("status") != "recording":
            return
        audio = audio_path(lid)
        if not audio.exists():
            continue
        dur = _duration(audio)
        off = m.get("live_offset", 0.0)
        if dur - off < 45:
            continue
        try:
            sents = transcribe(audio, offset=off, start_at=off, wait=False)  # skip a turn if a full pass is running
        except Exception as e:
            print("live transcribe failed", e, flush=True)
            continue
        if sents is None:
            continue
        # Keep the unfinished last sentence for the next pass.
        if len(sents) > 1:
            keep, next_off = sents[:-1], sents[-1]["start"]
        else:
            keep, next_off = sents, dur
        with _lock(lid):
            if load_meta(lid).get("status") != "recording":  # stopped or discarded while transcribing
                return
            live = lib._load(ldir(lid) / "live.json", [])
            live.extend(keep)
            lib._save(ldir(lid) / "live.json", live)
            save_meta(lid, live_offset=next_off)


def stop(lid, model="opus"):
    p = _caffeinate.pop(lid, None)
    if p:
        p.terminate()
    save_meta(lid, status="transcribing", ended=time.time())
    threading.Thread(target=_finish, args=(lid, model), daemon=True).start()


def _finish(lid, model):
    try:
        audio = audio_path(lid)
        if not audio.exists() or audio.stat().st_size < 2000:
            save_meta(lid, status="error", error="No audio was recorded (check the microphone permission).")
            return
        save_meta(lid, duration=_duration(audio))
        sents = transcribe(audio)
        lib._save(ldir(lid) / "transcript.json", sents)
        generate_notes(lid, model)
    except Exception as e:
        save_meta(lid, status="error", error=str(e)[:500])


# ------------------------------------------------------------------ import


TS = re.compile(r"^\s*[\[(]?((?:\d{1,2}:)?\d{1,2}:\d{2})[\])]?\s*[-–:]?\s*")


HEADER = re.compile(r"^(Meeting Title|Title|Date|Meeting participants|Participants|Transcript)\s*:(\s|$)", re.I)
SPEAKER = re.compile(r"^(Me|Them|Speaker\s*\d*|[A-Z][\w.' -]{0,30}):\s+")


def _secs(ts):
    parts = [int(x) for x in ts.split(":")]
    while len(parts) < 3:
        parts.insert(0, 0)
    return parts[0] * 3600 + parts[1] * 60 + parts[2]


def import_transcript(path, text, on_date=None, model="opus", sentences=None, source="imported", fill_from=None,
                      extra=None):
    """Turn a transcript into a lecture. `sentences` ([{start, end, text}], e.g. from Re/Play captions) is used as-is
    instead of parsing `text`. With `fill_from` (an earlier lecture of the same deck that only covered part of it),
    that lecture's slide notes are kept and the new transcript only fills the slides it had no notes for."""
    extra = extra or {}
    if extra.get("replay_id"):  # the same recording sent twice: reuse the lecture made the first time
        for m in list_for_deck(path):
            if m.get("replay_id") == extra["replay_id"] and m.get("status") != "error":
                return m["id"]
    lid = datetime.now().strftime("%Y%m%d-%H%M%S-") + uuid.uuid4().hex[:4]
    ldir(lid).mkdir(parents=True)
    sents = [{"start": s.get("start"), "end": s.get("end"), "text": s["text"].strip()}
             for s in sentences or [] if (s.get("text") or "").strip()]
    for line in ([] if sentences else text.splitlines()):
        line = line.strip()
        if not line or HEADER.match(line):
            continue
        m = TS.match(line)
        start = _secs(m.group(1)) if m else None
        body = line[m.end():] if m else line
        body = SPEAKER.sub("", body).strip()
        # Granola-style exports put a whole lecture on one line: split into sentences so quotes are precise.
        for sent in re.split(r"(?<=[.?!])\s+(?=[A-Z0-9\"'(])", body):
            if sent.strip():
                sents.append({"start": start, "end": None, "text": sent.strip()})
                start = None
    timed = [s["end"] or s["start"] for s in sents if (s["end"] or s["start"]) is not None]
    save_meta(lid, id=lid, **deck_info(path), date=on_date or date.today().isoformat(), started=time.time(),
              status="writing", source=source, fill_from=fill_from, duration=max(timed) if timed else None,
              **{k: v for k, v in extra.items() if k in ("replay_id", "replay_title", "replay_url", "replay_platform")})
    lib._save(ldir(lid) / "transcript.json", sents)
    lib._save(ldir(lid) / "events.json", [])
    threading.Thread(target=lambda: _safe_notes(lid, model), daemon=True).start()
    return lid


def _safe_notes(lid, model):
    try:
        generate_notes(lid, model)
    except Exception as e:
        save_meta(lid, status="error", error=str(e)[:500])


def regenerate(lid, model="opus"):
    if not (ldir(lid) / "transcript.json").exists() and audio_path(lid).exists():
        # Transcription never finished (e.g. it was interrupted): redo the whole thing, not just the notes.
        save_meta(lid, status="transcribing", error=None)
        threading.Thread(target=_finish, args=(lid, model), daemon=True).start()
        return
    save_meta(lid, status="writing", error=None)
    threading.Thread(target=lambda: _safe_notes(lid, model), daemon=True).start()


# ------------------------------------------------------------------ notes


def _fmt(t):
    if t is None:
        return ""
    t = int(t)
    return f"{t // 3600}:{t % 3600 // 60:02d}:{t % 60:02d}" if t >= 3600 else f"{t // 60}:{t % 60:02d}"


def _lines(sents, events, deck=None):
    """Number transcript lines and tag each with the slide the student was viewing at that moment."""
    ev = sorted([e for e in events if e.get("t") is not None and e.get("deck") in (None, deck)], key=lambda e: e["t"])
    out = []
    for n, s in enumerate(sents, 1):
        viewing = None
        if s.get("start") is not None:
            for e in ev:
                if e["t"] <= s["start"] + 0.5:
                    viewing = e.get("slide")
                else:
                    break
        tag = f"L{n}"
        if s.get("start") is not None:
            tag += f" {_fmt(s['start'])}"
        if viewing:
            tag += f" · viewing slide {viewing}"
        out.append(f"[{tag}] {s['text']}")
    return out


NOTES_PROMPT = """You are writing lecture notes for a university student. Attached: the full slide deck "{title}".
Below: the transcript of the lecture, one numbered line per sentence. {timing}

Write two things, using EXACTLY this plain-text format (no JSON, no code fences):

===SUMMARY===
A skimmable Markdown overview with these sections (use ### headings, bullets, keep it tight):
### In a nutshell  (3–6 bullets: what we learned today)
### Key concepts  (the ideas/definitions/equations that matter, one line each)
### To do next  (readings, prep, labs, anything the lecturer asked students to do; say "Nothing mentioned" if none)
### Assignments & deadlines  (dates, weightings, submission details; "None mentioned" if none)
### Exam tips  (anything flagged as examinable, common mistakes, "this will come up", emphasis)
### Worth remembering  (anecdotes, examples, admin details, anything else useful)

Then one block per slide that the lecturer actually discussed, in slide order:
===SLIDE <number>===
LINES: <comma-separated transcript line ranges spoken about this slide, e.g. 12-18, 40-41>
<Markdown notes: what the lecturer said about this slide that ISN'T already obvious from the slide itself —
explanations, examples, intuition, emphasis, warnings, exam hints. 2–7 bullets. Use LaTeX $...$ for maths.>

Rules:
- Slide numbers are PDF page numbers (1-based) of the attached deck.
- Match transcript to slides by content first; "viewing slide N" tags (if present) show which slide the student had open and are a strong hint.
- Only include slides that were discussed; skip slides that were not mentioned.
- LINES must point to the most relevant verbatim passages (at most ~4 ranges, each ≤ 12 lines).
- Never invent content that isn't in the transcript or slides.
- The transcript comes from automatic speech recognition and may contain mis-heard words (e.g. "teasone bridge" for
  "Wheatstone bridge"). Use the slides to work out what was meant and write the notes with the correct terms.
- Ignore side conversations, students chatting, and anything unrelated to the lecture content.

TRANSCRIPT:
{transcript}
"""


def _parse(text, sents):
    summary = ""
    slides = {}
    parts = re.split(r"^===(SUMMARY|SLIDE\s+(\d+))===\s*$", text, flags=re.M)
    # parts: [pre, tag, slide_no, body, tag, slide_no, body, ...]
    for i in range(1, len(parts) - 2, 3):
        tag, num, body = parts[i], parts[i + 1], parts[i + 2].strip()
        if tag == "SUMMARY":
            summary = body
            continue
        n = int(num)
        ranges = []
        m = re.match(r"LINES:\s*(.*)", body)
        if m:
            body = body[m.end():].strip()
            for a, b in re.findall(r"(\d+)\s*(?:-|–)?\s*(\d+)?", m.group(1)):
                a, b = int(a), int(b or a)
                if 1 <= a <= len(sents):
                    ranges.append((a, min(max(a, b), len(sents), a + 14)))
        quotes = []
        for a, b in ranges:
            chunk = sents[a - 1:b]
            quotes.append({"from": a, "to": b, "start": chunk[0].get("start"), "end": chunk[-1].get("end"),
                           "text": " ".join(s["text"] for s in chunk)})
        slides[n] = {"notes_md": body, "quotes": quotes}
    return summary, slides


def generate_notes(lid, model="opus"):
    m = save_meta(lid, status="writing")
    sents = lib._load(ldir(lid) / "transcript.json", [])
    if not sents:
        save_meta(lid, status="error", error="Transcript is empty.")
        return
    events = lib._load(ldir(lid) / "events.json", [])
    timed = any(s.get("start") is not None for s in sents)
    timing = ("Lines carry timestamps and, where known, which slide the student was viewing."
              if events else "Lines carry timestamps." if timed else "The transcript has no timestamps.")
    prompt = NOTES_PROMPT.format(title=m.get("deck_title"), timing=timing, transcript="\n".join(_lines(sents, events, m.get("deck"))))
    text = providers.current().with_pdf(m["deck"], prompt, providers.model_for("notes"))
    summary, slides = _parse(text, sents)
    if not summary and not slides:
        raise RuntimeError("Couldn't parse Claude's notes.")
    filled = None
    if m.get("fill_from"):
        slides, filled = _fill_gaps(m["fill_from"], slides)
    lib._save(ldir(lid) / "notes.json", {"summary_md": summary, "slides": {str(k): v for k, v in slides.items()}, "raw": text})
    if filled is not None:
        save_meta(lid, filled_slides=filled)
    files = _write_markdown(lid, summary, slides, sents)
    m = save_meta(lid, status="done", files=files, finished=time.time())
    for cb in ON_NOTES_DONE:
        try:
            cb(m)
        except Exception as e:
            print("notes-done hook failed", e, flush=True)


def _fill_gaps(old_lid, slides):
    """Keep the slide notes an earlier (partial) lecture already has; take the new notes only for the other slides.
    Kept quotes are tagged with their lecture, since their times and line numbers belong to that recording."""
    try:
        old = lib._load(ldir(old_lid) / "notes.json", None) or {}
    except ValueError:
        old = {}
    merged = {n: s for n, s in slides.items()}
    for k, s in (old.get("slides") or {}).items():
        merged[int(k)] = {**s, "quotes": [{**q, "lecture": q.get("lecture") or old_lid} for q in s.get("quotes", [])]}
    filled = sorted(n for n in slides if str(n) not in (old.get("slides") or {}))
    return dict(sorted(merged.items())), filled


def _write_markdown(lid, summary, slides, sents):
    m = load_meta(lid)
    if not config.load()["write_markdown"]:
        return {}
    base = (Path(m["course_dir"]) / "Lectures (SlideMate)") if m.get("course_dir") else (config.DATA / "lectures-md")
    base.mkdir(parents=True, exist_ok=True)
    stem = f"{m['date']} {m['deck_title']}"
    stem = re.sub(r'[/:*?"<>|]+', "-", stem)[:120]
    fs = {"summary": base / f"{stem} - summary.md", "slides": base / f"{stem} - slide notes.md",
          "transcript": base / f"{stem} - transcript.md"}
    head = f"Deck: `{m['deck']}` · {m['date']}"
    fs["summary"].write_text(f"# {m['deck_title']}: lecture summary\n\n{head}\n\n{summary}\n")
    out = [f"# {m['deck_title']}: slide-by-slide notes", "", head, ""]
    for n in sorted(slides):
        out += [f"## Slide {n}", "", slides[n]["notes_md"], ""]
        for q in slides[n]["quotes"]:
            when = f"[{_fmt(q['start'])}] " if q.get("start") is not None else ""
            out += [f"> {when}{q['text']}", ""]
    fs["slides"].write_text("\n".join(out))
    fs["transcript"].write_text(f"# {m['deck_title']}: transcript\n\n{head}\n\n" + "\n\n".join(
        (f"**{_fmt(s['start'])}** " if s.get("start") is not None else "") + s["text"] for s in sents) + "\n")
    return {k: str(v) for k, v in fs.items()}


def delete(lid):
    p = _caffeinate.pop(lid, None)
    if p:
        p.terminate()
    HEARTBEAT.pop(lid, None)
    with _lock(lid):
        m = load_meta(lid)
        save_meta(lid, status="deleted")
        for f in (m.get("files") or {}).values():
            Path(f).unlink(missing_ok=True)
        shutil.rmtree(ldir(lid), ignore_errors=True)


def get(lid):
    m = load_meta(lid)
    notes = lib._load(ldir(lid) / "notes.json", None)
    if notes:
        notes.pop("raw", None)
    live = lib._load(ldir(lid) / "live.json", []) if m.get("status") == "recording" else []
    return {"meta": m, "notes": notes, "live": live[-40:], "has_audio": audio_path(lid).exists(), "audio_type": "audio/mp4" if m.get("audio", "").endswith("mp4") else "audio/webm"}


def _latest_notes(path):
    for m in list_for_deck(path):
        if m.get("status") == "done":
            notes = lib._load(ldir(m["id"]) / "notes.json", None)
            if notes:
                return m, notes
    return None, None


def notes_version(path):
    """Changes whenever the deck gets new/regenerated lecture notes (so open tutor sessions can catch up)."""
    m, _ = _latest_notes(path)
    if not m:
        return ""
    f = ldir(m["id"]) / "notes.json"
    return f"{m['id']}:{int(f.stat().st_mtime)}"


def notes_context(path, limit=150000):
    """Latest finished lecture notes for a deck, as text for the tutor's context."""
    m, notes = _latest_notes(path)
    if not notes:
        return ""
    parts = [f"Lecture on {m['date']} — summary:\n{notes.get('summary_md', '')}"]
    for n, s in sorted(notes.get("slides", {}).items(), key=lambda kv: int(kv[0])):
        quotes = " / ".join(q["text"] for q in s.get("quotes", []))[:1500]
        parts.append(f"Slide {n} — lecturer's points:\n{s['notes_md']}\nVerbatim: {quotes}")
    return "\n\n".join(parts)[:limit]


def slide_notes(path, page):
    """What the lecturer said about one slide (notes + verbatim quotes), or ''."""
    m, notes = _latest_notes(path)
    s = (notes or {}).get("slides", {}).get(str(page))
    if not s:
        return ""
    quotes = "\n".join(f'- "{q["text"]}"' for q in s.get("quotes", []))[:4000]
    return f"What the lecturer said about slide {page} (lecture on {m['date']}):\n{s.get('notes_md', '')}" + (f"\n\nVerbatim:\n{quotes}" if quotes else "")


# The page recording a lecture pings every ~20 s (even while paused). If the pings stop (page reloaded, WebView
# crashed), the recording can't continue, so finish it rather than leaving it stuck as "recording".
HEARTBEAT = {}


def heartbeat(lid):
    HEARTBEAT[lid] = time.time()


def recording_now():
    """Is a window recording a lecture right now (heartbeat in the last minute)?"""
    return any(time.time() - t < 60 and load_meta(lid).get("status") == "recording" for lid, t in list(HEARTBEAT.items()))


def _abandon(lid, ended, note):
    save_meta(lid, status="transcribing", ended=ended, note=note)
    threading.Thread(target=_finish, args=(lid, None), daemon=True).start()


def watch_recordings(every=60):
    while True:
        time.sleep(every)
        check_recordings()


def check_recordings(silent_for=90):
    for d in LECTURES.iterdir():
        m = lib._load(d / "meta.json", None)
        if not m or m.get("status") != "recording":
            continue
        lid, audio = m.get("id"), audio_path(m.get("id"))
        last = HEARTBEAT.get(lid) or (audio.stat().st_mtime if audio.exists() else m.get("started", 0))
        if time.time() - last > (silent_for if lid in HEARTBEAT else 180):
            try:
                _abandon(lid, audio.stat().st_mtime if audio.exists() else time.time(),
                         "finished automatically: the recording page stopped (reloaded or closed)")
            except Exception as e:
                print("abandon failed", lid, e, flush=True)


def resume_unfinished(stale_after=180):
    """On startup: finish lectures whose processing was cut off (app quit mid-transcription), and recordings that
    were abandoned (crash/force-quit: no new audio for a few minutes), so nothing is left stuck."""
    for d in LECTURES.iterdir():
        for tmp in d.glob("tmp-*"):  # scratch audio left behind by a transcription that was cut off
            shutil.rmtree(tmp, ignore_errors=True)
        m = lib._load(d / "meta.json", None)
        if not m:
            continue
        st, lid = m.get("status"), m.get("id")
        try:
            if st in ("transcribing",):
                threading.Thread(target=_finish, args=(lid, None), daemon=True).start()
            elif st == "writing":
                regenerate(lid)
            elif st == "recording":
                audio = audio_path(lid)
                if audio.exists() and time.time() - audio.stat().st_mtime > stale_after:
                    _abandon(lid, audio.stat().st_mtime, "finished automatically after the app closed")
        except Exception as e:
            print("resume failed", lid, e, flush=True)
