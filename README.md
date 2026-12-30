# CueCheck

**Find the caption that plays while the narrator is silent.** CueCheck is a local preflight for finalized narrated shorts. It compares an optional SRT against the sound in a chosen audio stream. A silent pause *between* lines is not a problem; silence *under* a spoken line gets a seekable timestamp. It prints JSON and never modifies the export.

## Try it

Download this repository using **Code → Download ZIP**, or clone it with `git clone https://github.com/bariq2008/cuecheck.git`. Open a terminal in the extracted project folder.

Have Python 3.9+ and a build of FFmpeg with `ffmpeg` and `ffprobe` on your PATH (`silencedetect`, `freezedetect`, `astats`, `aresample`, `apad`, `atrim`, `ametadata` and `metadata` filters). No pip install, account, models or GPU required. Linux verified with Python 3.12 and FFmpeg 7.1; other OS/build combinations have not been verified.

```console
python3 cuecheck.py short.mp4 --srt narration.srt
python3 cuecheck.py multitrack.mkv --audio-track 1 --srt narration.srt
python3 cuecheck.py short.mp4 --srt narration.srt --silent-fraction 0.9
python3 -m unittest -v
```

On Windows use `py` instead of `python3`. Audio tracks are zero-based **among audio streams**. Pick an isolated narration stem when you have one. The optional SRT is a UTF-8 SubRip sidecar on the **final export timeline**. Supply just expected spoken lines, not music, Foley or scene labels. Without an SRT, the checker still measures the stream and long still frames.

Example: cue 2 spans 1.2–1.8 s, but that entire interval is quiet on audio track 0. Find this entry in the report’s `findings`, seek to 1.2 s in your editor and check the voice track before exporting again:

```json
{"code":"cue_mostly_silent","severity":"review","silent_fraction":1.0,"quiet_spans_s":[[1.2,1.8]],"cue":"2","start_s":1.2,"end_s":1.8}
```

## What gets reported

| Finding | Meaning |
| --- | --- |
| `cue_mostly_silent` | At least 80% of this cue overlaps detected quiet intervals (adjust with `--silent-fraction`). Includes the cue identifier, timing and exact intersecting spans, not the caption’s text. |
| `cue_out_of_bounds` | Cue starts at/after end of export or ends more than 50 ms past it. |
| `missing_audio`, `missing_video` | Required stream absent; a cover embedded in an audio file is not a playable video stream. |
| `silent_audio` | The selected stream's decoded peak stayed below −48 dBFS for the whole export. Distinct from no stream. |
| `near_full_scale` | Decoded sample peak reached −0.1 dBFS or above. Listen for distortion; this does **not** prove clipping. |
| `possible_freeze` | FFmpeg flagged at least 1.5 seconds of nearly identical frames using a −45 dB noise tolerance for compression artifacts. This may be an intentional end card. |
| `video_shorter_than_export` | If known, the first video stream ends over 250 ms before the container duration (e.g. picture ends with narration still running). |

Output uses schema version 1. Times are seconds from the export start. `sample_peak_dbfs: null` means digital silence. Exit codes: **0** = no findings, **1** = review/error findings (including warnings), **2** = invalid input or failed media tool; inspect `status` and per-finding `severity`. The CLI does not upload or write media. Successful reports omit filenames and caption text; input-error diagnostics may contain the local filename or media-tool error text and should be reviewed before sharing. Test fixtures are generated from synthetic noise, silence, moving patterns and solid/frozen frames in a temporary folder. The H.264/AAC integration cases require those codecs' encoders (`libx264`, `aac`); they skip when unavailable. `--help` outputs plain text instead of JSON.

## How it works and where it stops

FFprobe identifies local file streams and the container duration. FFmpeg decodes the first playable video and the selected audio stream, clearing incoming frame metadata before generating measurement values. The report reads filter-generated frame metadata, not human-readable diagnostic log text. To compare with SRT cues, the audio timeline includes the offset before a delayed stream begins and silence after a short track ends. `silencedetect` measures quiet runs below −48 dB for at least 150 ms. The checker sums actual intersections, not whole detected gaps.

- Silence is **not** speech recognition. Music or background sound can mask a missing voice; whispers can be flagged. No transcript accuracy, lip sync, loudness compliance, exact clipping or burnt-in caption checks. Lossy encoding may introduce enough visual changes to miss a still, and artistic holds may intentionally trigger the freeze heuristic. A clear report is not a quality guarantee.
- Works on finalized, trusted local files (MP4/MOV, Matroska/WebM, AVI, WAV, MP3, FLAC and Ogg); not a service for untrusted uploads. URLs, playlists, live streams and exports over 30 min are out of scope. Each media command has a 5-minute execution timeout.
- UTF-8 SubRip timestamps, unique cue identifiers and nonempty cue text are required; the SRT must be a regular file no larger than 8 MiB. Multiple blank-line separators are supported. Missing cue separators, duplicate IDs, malformed timing and invalid UTF-8 fail explicitly. Paths containing ASCII control characters are rejected for media inputs. Positioning directives, embedded captions, and HTML/transcript normalization are not supported.
- Containers that start more than 100 ms away from zero are deliberately rejected: some muxers report the duration as an absolute end timestamp. Re-export on a zero-based timeline. Audio edits with unusual timestamps, variable frame rate, and stream lengths different from container duration deserve human review. Known video-end times are reported, but container durations are only estimates for formats that omit stream durations. A freeze continuing through the final frame ends at the stream end when available, otherwise at container end.

## Contributing

A useful bug report includes platform, Python and FFmpeg versions, a minimal synthetic fixture if possible, the expected cue and observed finding. Do not upload private footage or voice recordings just to reproduce a bug. For changes, include a regression test and run `python3 -m unittest -v`. FFmpeg/ffprobe must be installed for integration cases; missing binaries or H.264/AAC encoders cause explicit skips. This initial release candidate was developed with AI assistance and verified with 23 local automated tests on Linux, including independent reruns. Native Windows and macOS compatibility are not yet verified. Feedback and reproducible bug reports are welcome.

MIT license. FFmpeg is a separate system dependency, not redistributed.
