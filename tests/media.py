"""Run on Windows with the project dependencies and bin/ffmpeg.exe: python tests/media.py."""
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import numpy as np

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))
import replay


def levels(path):
    pcm = subprocess.check_output([replay.FFMPEG, "-v", "error", "-i", str(path), "-map", "0:a:0",
                                   "-ac", "1", "-ar", "48000", "-f", "f32le", "pipe:1"])
    # Inspect each quarter second, including both sides of the 1-second segment boundary.
    signal = np.frombuffer(pcm, dtype="<f4")
    windows = signal[6000:90000].reshape(-1, 12000)
    spectrum = abs(np.fft.rfft(windows)) / 6000
    return spectrum[:, [100, 200, 300]]  # 400, 800 and 1200 Hz


def check_media(folder):
    rec = replay.Recorder(replay.DEFAULT_CONFIG)
    rec.titles = ["Всё", "Комп", "Discord", "Микрофон"]
    rec.mode = rec.encoders.index("libx264")
    monitor = {"adapter": 1, "output": 0, "vendor": 0x1002, "left": -320, "top": 0, "w": 320, "h": 240}
    cmd = rec._cmd(folder, rec.titles, monitor)
    assert "d3d11va=dda:1" in cmd and "ddagrab=output_idx=0" in cmd[cmd.index("-filter_complex") + 1]
    rec.gdigrab = True
    cmd = rec._cmd(folder, rec.titles, monitor)
    assert cmd[cmd.index("-offset_x") + 1] == "-320"
    # Substitute deterministic video for the desktop while keeping the actual PCM pipe and filters.
    cmd[cmd.index("-f"):cmd.index("desktop") + 1] = ["-f", "lavfi", "-i", "color=s=320x240:r=60:d=2"]
    times = np.arange(96000) / 48000
    stems = [0.10 * np.sin(2 * np.pi * frequency * times) for frequency in (400, 800, 1200)]
    interleaved = np.repeat(np.stack([sum(stems), *stems], axis=1), 2, axis=1)
    subprocess.run(cmd, input=(interleaved * 32767).astype("<i2").tobytes(), check=True)
    ts = folder / "recording.ts"
    segments = sorted(folder.glob("seg_*.ts"))
    assert len(segments) >= 2
    # A hotkey arriving during startup must wait until the first segment closes.
    rec.cfg = {**rec.cfg, "output_dir": str(folder), "monitor": 1}
    rec.started_at = time.time()
    rec.session_dir = folder
    startup = iter([[], segments[:1], segments[:2]])
    rec.segments = lambda: next(startup)
    old_buffer = replay.BUF_DIR
    try:
        replay.BUF_DIR = folder
        early = rec.save_clip("secondary")
    finally:
        replay.BUF_DIR = old_buffer
        del rec.segments
    assert "Video: h264" in replay.clip_codec(early)
    ts.write_bytes(b"".join(p.read_bytes() for p in segments))
    clip = folder / "clip.mp4"
    rec._write_clip(clip, ["-i", str(ts)])
    assert replay.clip_codec(clip).count(": Audio:") == 1
    baseline = levels(clip)
    assert np.all(baseline > 0.07), baseline

    legacy = folder / "legacy.mp4"
    replay.run_media([replay.FFMPEG, "-v", "error", "-i", str(ts), "-map", "0", "-c", "copy", str(legacy)])
    for original in (clip, legacy):
        info = replay.clip_codec(original)
        source, layout = replay.audio_layout(original, info)
        assert len(layout) == 3
        if original == clip:
            assert [name for _, name in layout] == rec.titles[1:]
        export = folder / (original.stem + "-shared.mp4")
        tracks = [{"index": i, "volume": v} for (i, _), v in zip(layout, [1, 0, 0.5])]
        replay.export_clip_file(original, export, tracks)
        assert replay.clip_codec(export).count(": Audio:") == 1
        ratio = levels(export) / baseline
        np.testing.assert_allclose(ratio[:, 0], 1, atol=0.06)
        assert np.all(ratio[:, 1] < 0.01), ratio
        np.testing.assert_allclose(ratio[:, 2], 0.5, atol=0.04)


def check_backlog():
    source = replay.Buffered(1)
    # FFmpeg stops reading for 0.8 s. All 80 already captured callbacks must survive.
    samples = np.linspace(-0.8, 0.8, 38400, dtype=np.float32)
    stereo = np.column_stack((samples, samples))
    for block in np.split(stereo, 80):
        source.push(block)
    recovered = np.concatenate([source.take(480) for _ in range(80)])
    np.testing.assert_array_equal(recovered, stereo)


def check_frozen_capture():
    rec = replay.Recorder({**replay.DEFAULT_CONFIG, "fps": 30})
    # Segment rotation still happens when NVENC encodes nearly all repeats.
    repeated = [116675, 494, 93, 89, 88] + [84] * 25
    rec.frame_sizes.extend(repeated * 4)
    assert replay.mostly_repeated(list(rec.frame_sizes))
    rec.frame_sizes.extend([8400, 3200, 5100] * 10)
    assert not replay.mostly_repeated(list(rec.frame_sizes)[-30:])
    rec.gdigrab = True
    mon = {"adapter": 0, "output": 0, "vendor": 0x10DE, "left": 0, "top": 0, "w": 1920, "h": 1080}
    cmd = rec._cmd(Path("."), [], mon)
    assert "gdigrab" in cmd and "-stats_enc_post:v" not in cmd


if __name__ == "__main__":
    check_frozen_capture()
    check_backlog()
    with tempfile.TemporaryDirectory() as tmp:
        check_media(Path(tmp))
    print("PASS: frozen capture, early save, audio backlog, segment muxing, default mix, legacy and new exports")
