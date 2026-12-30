"""CueCheck: local, narration-aware preflight for short video exports."""
import argparse
import json
import math
from pathlib import Path
import re
import subprocess
import sys

FORMATS = "mov,matroska,webm,avi,wav,mp3,flac,ogg"
SAFE_INPUT = ["-protocol_whitelist", "file", "-format_whitelist", FORMATS]
STAMP = r"(\d{2}):([0-5]\d):([0-5]\d)[,.](\d{3})"
TIMING = re.compile(rf"^{STAMP}\s+-->\s+{STAMP}$")
NUM = r"(-?\d+(?:\.\d+)?(?:[eE][+-]?\d+)?)"
MAX_SRT_BYTES = 8 * 1024 * 1024
TOL = 0.05   # export/container rounding, in seconds


def run(cmd):
    p = subprocess.run(cmd, capture_output=True, text=True, errors="replace",
                       timeout=300, stdin=subprocess.DEVNULL)
    if p.returncode:
        raise ValueError(p.stderr.strip().splitlines()[-1] if p.stderr.strip()
                         else "Media command failed.")
    return p


def stamp(groups):
    h, m, s, ms = map(int, groups)
    return 3600*h + 60*m + s + ms/1000


def srt_cues(text):
    """Strict UTF-8 SubRip: optional numeric index, timing line, nonempty text."""
    text = text.lstrip("\ufeff").replace("\r\n", "\n").replace("\r", "\n").strip()
    if not text:
        raise ValueError("SRT is empty")
    cues = []
    ids = set()
    for i, block in enumerate(re.split(r"\n(?:[ \t]*\n)+", text), 1):
        lines = block.splitlines()
        idx = str(i)
        if lines and lines[0].strip().isdigit():
            idx = lines.pop(0).strip()
        match = TIMING.fullmatch(lines[0].strip()) if lines else None
        if not match or not any(x.strip() for x in lines[1:]):
            raise ValueError(f"SRT block {i} has invalid timing or no text")
        if any(re.match(r"^\d+:\d+:\d+[,.]\d+\s+-->", line.strip()) for line in lines[1:]):
            raise ValueError(f"SRT block {i} contains another timing line without a separator")
        if idx in ids:
            raise ValueError(f"SRT block {i} has a duplicate cue identifier")
        ids.add(idx)
        a, b = stamp(match.groups()[:4]), stamp(match.groups()[4:])
        if b <= a:
            raise ValueError(f"SRT block {i} ends at or before its start")
        cues.append((idx, a, b))
    return cues


def read_srt(path):
    if not path.is_file():
        raise ValueError("Expected an existing local SRT file")
    with path.open("rb") as f:
        data = f.read(MAX_SRT_BYTES+1)
    if len(data) > MAX_SRT_BYTES:
        raise ValueError("SRT file exceeds 8 MiB limit")
    try:
        text = data.decode("utf-8-sig")
    except UnicodeDecodeError:
        raise ValueError("SRT must be valid UTF-8") from None
    return srt_cues(text)


def intervals(metadata, start, end, duration):
    marks = re.compile(r"^(?:" + re.escape(start) + "|" + re.escape(end) + r")=" + NUM + r"$", re.MULTILINE)
    windows = []
    active = None
    for m in marks.finditer(metadata):
        t = min(duration, max(0, float(m.group(1))))
        if m.group(0).startswith(start + "="):
            active = t
        elif active is not None:
            if t > active:
                windows.append((active, t))
            active = None
    if active is not None and duration > active:
        windows.append((active, duration))
    return windows


def cue_findings(cues, quiet, duration, min_fraction):
    findings = []
    for idx, a, b in cues:
        common = dict(cue=idx, start_s=a, end_s=b)
        if b > duration+TOL or a >= duration:
            findings.append(dict(code="cue_out_of_bounds", severity="error", **common))
            continue
        measured_end = min(b, duration)
        hits = [(max(x,a), min(y,measured_end)) for x,y in quiet if x<measured_end and y>a]
        fraction = sum(y-x for x,y in hits)/(measured_end-a)
        if fraction >= min_fraction - 1e-9:
            findings.append(dict(code="cue_mostly_silent", severity="review",
                                 silent_fraction=round(fraction, 3),
                                 quiet_spans_s=[[round(x,3), round(y,3)] for x,y in hits],
                                 **common))
    return findings


def scan(path, srt=None, track=0, fraction=0.80):
    if not path.is_file():
        raise ValueError("Expected an existing local media file")
    if track < 0 or not 0 < fraction <= 1:
        raise ValueError("Choose a nonnegative audio index and a fraction in (0,1]")
    tracks = read_srt(srt) if srt is not None else None
    path = str(path.resolve())
    if any(ord(char)<32 or ord(char)==127 for char in path):
        raise ValueError("Media paths must not contain control characters")
    meta = json.loads(run(["ffprobe","-v","error",*SAFE_INPUT,"-show_streams","-show_format",
                           "-of","json","-i",path]).stdout)
    total = float(meta.get("format",{}).get("duration", "nan"))
    if not math.isfinite(total) or not 0 < total <= 1800:
        raise ValueError("Expected a finalized export with known duration of at most 30 minutes")
    start = float(meta.get("format",{}).get("start_time") or 0)
    if not math.isfinite(start) or abs(start) > 0.10:
        raise ValueError("Nonzero container start: export a zero-based timeline before checking SRT cues")
    streams = meta.get("streams", [])
    audio = [s for s in streams if s["codec_type"]=="audio"]
    video = [s for s in streams if s["codec_type"]=="video" and not s.get("disposition",{}).get("attached_pic")]
    findings = []
    metrics = dict(container_duration_s=round(total,3), audio_streams=len(audio), video_streams=len(video))
    prefix = ["ffmpeg","-hide_banner","-nostats","-nostdin","-xerror","-loglevel","error",*SAFE_INPUT,"-i",path]
    if not video:
        findings.append(dict(code="missing_video",severity="error"))
    else:
        frame_meta = run([*prefix,"-map",f"0:{video[0]['index']}","-vf",
                          "metadata=mode=delete,freezedetect=n=-45dB:d=1.5,metadata=mode=print:file=-",
                          "-an","-abort_on","empty_output","-f","null","-"]).stdout
        # The detector can leave a final freeze open; use this stream's end when reported.
        v = video[0]
        try:
            vstart = max(0., float(v.get("start_time",0))-start)
            vend = min(total, vstart+float(v["duration"]))
            if not math.isfinite(vend) or vend < vstart:
                raise ValueError("Unknown video stream end")
            metrics["video_end_s"] = round(vend,3)
            if total-vend > .25:
                findings.append(dict(code="video_shorter_than_export",severity="review",
                                     end_s=round(vend,3)))
        except (KeyError,ValueError):
            vend = total
        freezes = intervals(frame_meta,"lavfi.freezedetect.freeze_start","lavfi.freezedetect.freeze_end",vend)
        findings.extend(dict(code="possible_freeze",severity="review",start_s=round(a,3),
                             end_s=round(b,3)) for a,b in freezes)
    quiet = []
    if not audio and track == 0:
        findings.append(dict(code="missing_audio",severity="error"))
    elif track >= len(audio):
        raise ValueError(f"Audio track {track} does not exist; found {len(audio)}")
    else:
        metrics["selected_audio_track"] = track
        filt = (f"ametadata=mode=delete,aresample=async=1:first_pts=0,apad=whole_dur={total:.6f},atrim=end={total:.6f},"
                "silencedetect=noise=-48dB:d=0.15,astats=metadata=1:reset=0:"
                "measure_perchannel=none:measure_overall=Peak_level,ametadata=mode=print:file=-")
        frame_meta = run([*prefix,"-map",f"0:{audio[track]['index']}","-af",filt,
                          "-vn","-abort_on","empty_output","-f","null","-"]).stdout
        peak_values = re.findall(r"^lavfi\.astats\.Overall\.Peak_level=(-inf|[-+]?\d+(?:\.\d+)?)$",
                                 frame_meta, re.MULTILINE)
        if not peak_values:
            raise ValueError("Could not measure decoded audio peak")
        peak = float(peak_values[-1])
        metrics["sample_peak_dbfs"] = round(peak,3) if math.isfinite(peak) else None
        quiet = intervals(frame_meta,"lavfi.silence_start","lavfi.silence_end",total)
        metrics["silence_intervals_s"] = [[round(a,3), round(b,3)] for a,b in quiet]
        if peak < -48:
            findings.append(dict(code="silent_audio",severity="error"))
        if peak >= -0.1:
            findings.append(dict(code="near_full_scale",severity="review"))
    if tracks is not None:
        metrics["caption_cues"] = len(tracks)
        findings.extend(cue_findings(tracks,quiet,total,fraction))
    status = "error" if any(f["severity"]=="error" for f in findings) else ("review" if findings else "clear")
    return {"schema":1,"status":status,"metrics":metrics,"findings":findings}


class JsonArgumentParser(argparse.ArgumentParser):
    def error(self, message):
        print(json.dumps({"schema":1,"status":"input_error","message":message},allow_nan=False))
        self.exit(2)


def main(argv=None):
    p = JsonArgumentParser(description=__doc__)
    p.add_argument("media",type=Path)
    p.add_argument("--srt",type=Path,help="UTF-8 spoken-narration cues, not sound-description captions")
    p.add_argument("--audio-track",type=int,default=0,help="zero-based index among audio streams")
    p.add_argument("--silent-fraction",type=float,default=.80,help="fraction of a cue that must be quiet (default .80)")
    args = p.parse_args(argv)
    try:
        report = scan(args.media,args.srt,args.audio_track,args.silent_fraction)
    except (OSError,ValueError,subprocess.TimeoutExpired) as e:
        print(json.dumps({"schema":1,"status":"input_error","message":str(e)},allow_nan=False))
        return 2
    print(json.dumps(report,indent=2,allow_nan=False))
    return int(report["status"] != "clear")


if __name__ == "__main__":
    sys.exit(main())
