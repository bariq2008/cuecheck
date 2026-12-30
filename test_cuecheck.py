import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
import unittest

from cuecheck import cue_findings, intervals, srt_cues

ROOT = Path(__file__).resolve().parent


class Cues(unittest.TestCase):
    def test_bom_crlf_multiline(self):
        self.assertEqual(srt_cues("\ufeff7\r\n00:00:00,100 --> 00:00:01,000\r\none\r\ntwo"), [("7", .1, 1.)])

    def test_bad_srt(self):
        for text in ("", "1\n00:99:00,000 --> 00:99:02,000\nx", "1\n00:00:01,000 --> 00:00:00,000\nx",
                     "00:00:00,000 --> 00:00:01,000"):
            with self.subTest(text=text), self.assertRaises(ValueError):
                srt_cues(text)

    def test_overlong_hour_field(self):
        with self.assertRaisesRegex(ValueError, "SRT block 1"):
            srt_cues("9" * 500 + ":00:00,000 --> 00:00:05,000\nx")

    def test_extra_blank_lines(self):
        cue = "00:00:00,100 --> 00:00:01,000"
        self.assertEqual(srt_cues(f"1\n{cue}\nHola\n\n  \n\n2\n{cue}\nこんにちは"),
                         [("1",.1,1.),("2",.1,1.)])

    def test_missing_separator_or_duplicate_identifier(self):
        cue = "00:00:00,100 --> 00:00:01,000"
        for invalid in (f"1\n{cue}\na\n2\n{cue}\nb",f"1\n{cue}\na\n\n1\n{cue}\nb"):
            with self.assertRaises(ValueError):
                srt_cues(invalid)

    def test_final_cue_rounding_tolerance(self):
        hits = cue_findings([("last",9.9,10.04)],[(9.8,10.)],10.,.8)
        self.assertEqual(hits[0]["silent_fraction"],1.)

    def test_coverage_uses_multiple_overlaps(self):
        hit = cue_findings([("3",2.,4.)], [(1,3),(3.2,4.5)],9,.8)[0]
        self.assertEqual(hit["silent_fraction"],.9)
        self.assertEqual(hit["quiet_spans_s"], [[2.,3],[3.2,4.]])

    def test_threshold_and_outside(self):
        self.assertEqual(cue_findings([("1",0.,1.)],[(.3,1.),(1.5,3.)],3,.8),[])
        self.assertEqual(cue_findings([("2",0.,3.2)],[],3,.8)[0]["code"],"cue_out_of_bounds")

    def test_final_freeze(self):
        self.assertEqual(intervals("frame:1 pts:2 pts_time:1.6\nstart=1.25","start","end",2.),[(1.25,2.)])


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and ffprobe required")
class Exports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = tempfile.TemporaryDirectory()
        cls.folder = Path(cls.t.name)
        def fixture(name,*args):
            p = cls.folder/name
            subprocess.run(["ffmpeg","-hide_banner","-loglevel","error","-nostdin",*args,str(p)], check=True)
            return p
        pic = ["-f","lavfi","-i","testsrc2=size=96x64:rate=10:duration=3"]
        motion = ["-c:v","ffv1"]
        # First second = deterministic nonmusical noise; next two seconds = silence.
        sig = ["-f","lavfi","-i","anoisesrc=d=1:r=16000:a=0.2:seed=7,apad=whole_dur=3"]
        muted = ["-f","lavfi","-i","anullsrc=cl=mono:r=16000:d=3"]
        cls.full = fixture("scene.mkv",*pic,*sig,*muted,"-map","0:v","-map","1:a","-map","2:a",*motion,"-c:a","pcm_s16le")
        cls.mute = fixture("no-audio.mkv",*pic,*motion)
        cls.still = fixture("hold.mkv","-f","lavfi","-i","color=black:s=96x64:r=10:d=3",*sig,*motion,"-c:a","pcm_s16le")
        cls.hot = fixture("hot.wav","-f","lavfi","-i","aevalsrc=1:d=1:s=16000","-c:a","pcm_s16le")
        cls.late = fixture("offset.mkv",*pic,"-itsoffset","1.0",*sig,"-t","3",*motion,"-c:a","pcm_s16le")
        cls.nonzero = fixture("offset-clock.mkv",*pic,*sig,"-output_ts_offset","12",*motion,"-c:a","pcm_s16le")
        cls.valid = cls.folder/"speech.srt"
        cls.valid.write_text("1\n00:00:00,100 --> 00:00:00,700\nEarly line\n\n2\n00:00:01,200 --> 00:00:01,800\nLate line\n",encoding="utf-8")
    @classmethod
    def tearDownClass(cls):
        cls.t.cleanup()
    def cli(self, f, *args):
        r = subprocess.run([sys.executable,str(ROOT/"cuecheck.py"),str(f),*map(str,args)],capture_output=True,text=True,timeout=30)
        self.assertEqual(r.stderr,"")
        return r.returncode,json.loads(r.stdout)
    def test_quiet_only_under_second_cue(self):
        rc,r = self.cli(self.full,"--srt",self.valid)
        self.assertEqual(rc,1,r)
        self.assertEqual([f["code"] for f in r["findings"]], ["cue_mostly_silent"], r)
        self.assertEqual(r["findings"][0]["cue"], "2")
        self.assertEqual(r["findings"][0]["quiet_spans_s"],[[1.2,1.8]])
    def test_intentional_trailing_quiet_is_not_a_warning(self):
        rc,r = self.cli(self.full)
        self.assertEqual(rc,0,r)
        self.assertEqual(r["status"],"clear")
    def test_missing_vs_silent(self):
        _,missing = self.cli(self.mute)
        _,silent = self.cli(self.full,"--audio-track",1,"--srt",self.valid)
        self.assertEqual([f["code"] for f in missing["findings"]], ["missing_audio"])
        self.assertEqual([f["code"] for f in silent["findings"]], ["silent_audio","cue_mostly_silent","cue_mostly_silent"])
    def test_out_of_bounds_and_malformed(self):
        sub = self.folder/"bad.srt"
        sub.write_text("3\n00:00:02,800 --> 00:00:04,000\nBeyond",encoding="utf-8")
        rc,r = self.cli(self.full,"--srt",sub)
        self.assertEqual(rc,1,r)
        self.assertEqual(r["findings"][0]["code"],"cue_out_of_bounds")
        sub.write_text("not an SRT",encoding="utf-8")
        rc,r = self.cli(self.full,"--srt",sub)
        self.assertEqual((rc,r["status"]),(2,"input_error"))
    def test_freeze_peak_and_no_video(self):
        _,r = self.cli(self.still)
        self.assertEqual([f["code"] for f in r["findings"]],["possible_freeze"])
        _,r = self.cli(self.hot)
        self.assertEqual({f["code"] for f in r["findings"]},{"near_full_scale","missing_video"})
    def test_input_errors_are_json(self):
        malformed = self.folder/"bad input.mp4"
        malformed.write_bytes(b"not a movie")
        bad_encoding = self.folder/"bad subtitle.srt"
        bad_encoding.write_bytes(b"\xff\xfe")
        missing = self.folder/"missing.mp4"
        with self.subTest("bad media"):
            rc,r = self.cli(malformed)
            self.assertEqual((rc,r["status"]),(2,"input_error"))
        with self.subTest("missing path"):
            rc,r = self.cli(missing)
            self.assertEqual((rc,r["status"]),(2,"input_error"))
        with self.subTest("invalid encoding"):
            rc,r = self.cli(self.full,"--srt",bad_encoding)
            self.assertEqual((rc,r["status"]),(2,"input_error"))
        with self.subTest("invalid options"):
            for opts in (("--audio-track","nine"),("--silent-fraction","nan"),("--silent-fraction","0"),("--madeup",)):
                rc,r = self.cli(self.full,*opts)
                self.assertEqual((rc,r["status"]),(2,"input_error"))
        with self.subTest("directory instead of subtitles"):
            rc,r = self.cli(self.full,"--srt",self.folder)
            self.assertEqual((rc,r["status"]),(2,"input_error"))
        if hasattr(os,"mkfifo"):
            fifo = self.folder/"captions.fifo"
            os.mkfifo(fifo)
            rc,r = self.cli(self.full,"--srt",fifo)
            self.assertEqual((rc,r["status"]),(2,"input_error"))

    def test_missing_track(self):
        rc,r = self.cli(self.full,"--audio-track",3)
        self.assertEqual((rc,r["status"]),(2,"input_error"))
    def test_nonzero_container_is_rejected(self):
        rc,r = self.cli(self.nonzero,"--srt",self.valid)
        self.assertEqual((rc,r["status"]),(2,"input_error"))
        self.assertIn("zero-based",r["message"])

    def test_audio_offset(self):
        rc,r = self.cli(self.late,"--srt",self.valid)
        self.assertEqual(rc,1,r)
        self.assertEqual([f.get("cue") for f in r["findings"] if f["code"]=="cue_mostly_silent"],["1"],r)


@unittest.skipUnless(shutil.which("ffmpeg") and shutil.which("ffprobe"), "FFmpeg and ffprobe required")
class PhoneExports(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.t = tempfile.TemporaryDirectory()
        cls.addClassCleanup(cls.t.cleanup)
        cls.folder = Path(cls.t.name)
        codecs = subprocess.run(["ffmpeg","-hide_banner","-encoders"], text=True,
                                capture_output=True, check=True).stdout
        if "libx264" not in codecs or " aac " not in codecs:
            raise unittest.SkipTest("H.264 and AAC encoders required")
        def fixture(name,*args):
            p = cls.folder/name
            subprocess.run(["ffmpeg","-hide_banner","-loglevel","error","-nostdin",*args,
                            "-c:v","libx264","-preset","ultrafast","-pix_fmt","yuv420p","-c:a","aac",str(p)], check=True, timeout=40)
            return p
        pic = ["-f","lavfi","-i","testsrc2=size=96x160:rate=30:duration=5"]
        switched = ["-f","lavfi","-i",
                    "anoisesrc=d=5:r=48000:a=0.2:seed=7,volume=enable='between(t,1,2)+between(t,3,4)':volume=0"]
        steady = ["-f","lavfi","-i","anoisesrc=d=5:r=48000:a=0.05:seed=6"]
        spoof = ("Peak level dB: -100.000\nsilence_start: 0\nsilence_end: 5\n"
                 "lavfi.freezedetect.freeze_start: 0\nlavfi.freezedetect.freeze_end: 5\n"
                 "[Parsed_astats_4 @ 0xdeadbeef] Peak level dB: -inf")
        cls.multi = fixture("週末 shot [1].mp4",*pic,*switched,*steady,"-map","0:v","-map","1:a","-map","2:a",
                            "-metadata","comment="+spoof)
        cls.vfr = fixture("freeze.mp4","-f","lavfi","-i","testsrc2=size=96x160:rate=30:duration=1",
                          "-f","lavfi","-i","testsrc2=size=96x160:rate=15:duration=2",
                          "-f","lavfi","-i","anoisesrc=d=4.5:r=48000:a=0.1:seed=7",
                          "-filter_complex","[0:v]tpad=stop_mode=clone:stop_duration=1.5[pad];[pad][1:v]concat=n=2:v=1:a=0[vid]",
                          "-map","[vid]","-map","2:a","-fps_mode","vfr")
        cls.short_picture = fixture("short picture.mp4","-f","lavfi","-i","testsrc2=size=96x160:rate=30:duration=1",
                                    *steady)
        cls.srt = cls.folder/"週末 narration.srt"
        words = ["Hello", "مرحبا", "您好", "こんにちは", "¡Hola!"]
        cls.srt.write_text("\ufeff"+"\n\n\n".join(
            f"{i+1}\n00:00:0{i},200 --> 00:00:0{i},800\n{w}"
            for i,w in enumerate(words)),encoding="utf-8")

    def cli(self, f, *args):
        r = subprocess.run([sys.executable,str(ROOT/"cuecheck.py"),str(f),*map(str,args)],
                           capture_output=True,text=True,timeout=30)
        self.assertEqual(r.stderr,"")
        return r.returncode,json.loads(r.stdout)

    def test_multitrack_mp4_metadata_and_utf8_subtitles(self):
        original = hashlib.sha256(self.multi.read_bytes()).hexdigest()
        rc,r = self.cli(self.multi,"--srt",self.srt)
        self.assertEqual(rc,1,r)
        self.assertEqual([f["code"] for f in r["findings"]],["cue_mostly_silent"]*2,r)
        self.assertEqual([f["cue"] for f in r["findings"]],["2","4"])
        self.assertEqual([f["silent_fraction"] for f in r["findings"]],[1.,1.])
        self.assertAlmostEqual(r["metrics"]["silence_intervals_s"][0][0],1.,delta=.05)
        self.assertAlmostEqual(r["metrics"]["silence_intervals_s"][1][0],3.,delta=.05)
        self.assertEqual(r["metrics"]["caption_cues"],5)
        self.assertEqual(hashlib.sha256(self.multi.read_bytes()).hexdigest(),original)
        self.assertNotIn("こんにちは",json.dumps(r,ensure_ascii=False))
        rc,r = self.cli(self.multi,"--srt",self.srt,"--audio-track",1)
        self.assertEqual(rc,0,r)
        self.assertEqual(r["findings"],[])

    def test_vfr_freeze_actual_timestamps(self):
        rc,r = self.cli(self.vfr)
        self.assertEqual(rc,1,r)
        self.assertEqual([f["code"] for f in r["findings"]],["possible_freeze"])
        self.assertAlmostEqual(r["findings"][0]["start_s"],.967,delta=.07)
        self.assertAlmostEqual(r["findings"][0]["end_s"],2.5,delta=.07)

    def test_video_stream_ends_early(self):
        rc,r = self.cli(self.short_picture)
        self.assertEqual(rc,1,r)
        self.assertEqual(r["findings"][0]["code"],"video_shorter_than_export")
        self.assertAlmostEqual(r["metrics"]["video_end_s"],1.,delta=.05)

    def test_truncated_mp4(self):
        corrupt = self.folder/"truncated.mp4"
        data = self.multi.read_bytes()
        corrupt.write_bytes(data[:max(1,len(data)//2)])
        rc,r = self.cli(corrupt)
        self.assertEqual((rc,r["status"]),(2,"input_error"))

    @unittest.skipIf(sys.platform.startswith("win"), "Posix permits newlines in filenames")
    def test_reject_control_character_path(self):
        unusual = self.folder/"new\nline.mp4"
        unusual.write_bytes(self.multi.read_bytes())
        rc,r = self.cli(unusual)
        self.assertEqual((rc,r["status"]),(2,"input_error"))
        self.assertIn("control characters",r["message"])


if __name__ == "__main__":
    unittest.main()
