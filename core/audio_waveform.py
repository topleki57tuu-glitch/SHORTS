"""
Audio Waveform Visualizer.
Renders an elegant, neon-glowing 24-bar audio visualizer above the subtitles,
pulsating in real time to the voiceover audio track.
"""

import random
import numpy as np
from PIL import Image, ImageDraw, ImageFilter
from moviepy.editor import VideoClip

from config import settings
from core.logger import logger


def generate_waveform_clip(audio_path: str, duration: float, fps: int = 30) -> VideoClip:
    """Creates a transparent VideoClip overlay with the dynamic waveform."""
    # Gate owned by ``video_composer`` via ``overlay_bandits.pick``;
    # helper stays renderable for smoke tests / direct preview tools.

    logger.info(f"Generating audio waveform overlay from {audio_path}...")
    try:
        # Read the WAV directly via the stdlib ``wave`` module + numpy.
        # Rationale: moviepy's ``AudioFileClip.to_soundarray`` calls
        # ``np.stack`` on a generator under recent numpy releases, which
        # raises "arrays to stack must be passed as a sequence". The
        # pipeline always feeds this function a normalised .wav, so the
        # plain ``wave`` reader is both lighter and crash-free.
        import wave  # stdlib, no extra dep
        try:
            with wave.open(audio_path, "rb") as wf:
                n_channels = wf.getnchannels()
                sampwidth = wf.getsampwidth()           # bytes per sample
                audio_fps_real = wf.getframerate()
                n_frames = wf.getnframes()
                raw = wf.readframes(n_frames)
            # Map sample width to numpy dtype. wave only emits little-endian
            # signed PCM (or 8-bit unsigned), matching these dtypes.
            dtype = {1: np.uint8, 2: np.int16, 3: None, 4: np.int32}.get(sampwidth)
            if dtype is None:
                raise ValueError(f"unsupported sampwidth={sampwidth}")
            sound_array = np.frombuffer(raw, dtype=dtype)
            if n_channels > 1:
                sound_array = sound_array.reshape(-1, n_channels).mean(axis=1)
            # Normalise int PCM to float [-1, 1] so RMS arithmetic is sane.
            if sound_array.dtype == np.uint8:
                sound_array = (sound_array.astype(np.float32) - 128.0) / 128.0
            else:
                max_val = float(np.iinfo(sound_array.dtype).max) or 1.0
                sound_array = sound_array.astype(np.float32) / max_val
            # Down-sample by stride to the bucket-rate the rest of the
            # function assumes (4000 Hz). Avoids resampy as a hard dep.
            audio_fps = 4000
            stride = max(1, audio_fps_real // audio_fps)
            sound_array = sound_array[::stride]
        except Exception as wave_err:
            # Fallback: if the file actually exists on disk, transcode it to a standard temporary PCM WAV file using FFmpeg,
            # then read it with the standard wave module, avoiding MoviePy's crash-prone to_soundarray function.
            import os
            if os.path.exists(audio_path):
                logger.debug(
                    f"audio_waveform: stdlib wave path failed ({wave_err}); "
                    f"attempting FFmpeg transcoding fallback for {audio_path}"
                )
                import tempfile
                import subprocess
                from imageio_ffmpeg import get_ffmpeg_exe
                
                ffmpeg = get_ffmpeg_exe()
                temp_wav_fd, temp_wav_path = tempfile.mkstemp(suffix=".wav")
                os.close(temp_wav_fd)
                
                try:
                    cmd = [
                        ffmpeg, "-y",
                        "-i", audio_path,
                        "-vn",
                        "-acodec", "pcm_s16le",
                        "-ac", "1",
                        "-ar", "16000",
                        temp_wav_path
                    ]
                    subprocess.run(cmd, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, check=True)
                    
                    with wave.open(temp_wav_path, "rb") as wf:
                        n_channels = wf.getnchannels()
                        sampwidth = wf.getsampwidth()
                        audio_fps_real = wf.getframerate()
                        n_frames = wf.getnframes()
                        raw = wf.readframes(n_frames)
                    
                    dtype = {1: np.uint8, 2: np.int16, 3: None, 4: np.int32}.get(sampwidth)
                    if dtype is None:
                        raise ValueError(f"unsupported sampwidth={sampwidth} in transcoded wav")
                    sound_array = np.frombuffer(raw, dtype=dtype)
                    if n_channels > 1:
                        sound_array = sound_array.reshape(-1, n_channels).mean(axis=1)
                    
                    if sound_array.dtype == np.uint8:
                        sound_array = (sound_array.astype(np.float32) - 128.0) / 128.0
                    else:
                        max_val = float(np.iinfo(sound_array.dtype).max) or 1.0
                        sound_array = sound_array.astype(np.float32) / max_val
                    
                    audio_fps = 4000
                    stride = max(1, audio_fps_real // audio_fps)
                    sound_array = sound_array[::stride]
                except Exception as ffmpeg_err:
                    logger.warning(
                        f"audio_waveform: FFmpeg transcoding failed ({ffmpeg_err}); "
                        f"falling back to moviepy AudioFileClip"
                    )
                    # If ffmpeg transcoding failed, fall back to moviepy
                    from moviepy.editor import AudioFileClip
                    audio = AudioFileClip(audio_path)
                    audio_fps = 4000
                    sound_array = audio.to_soundarray(fps=audio_fps)
                    if len(sound_array.shape) > 1:
                        sound_array = np.mean(sound_array, axis=1)
                finally:
                    if os.path.exists(temp_wav_path):
                        try:
                            os.remove(temp_wav_path)
                        except Exception as clean_err:
                            logger.warning(f"audio_waveform: failed to remove temp file {temp_wav_path}: {clean_err}")
            else:
                # File does not exist (e.g. mock in test), fall back to moviepy
                logger.debug(
                    f"audio_waveform: file {audio_path} does not exist on disk; "
                    f"falling back to moviepy AudioFileClip"
                )
                from moviepy.editor import AudioFileClip
                audio = AudioFileClip(audio_path)
                audio_fps = 4000
                sound_array = audio.to_soundarray(fps=audio_fps)
                if len(sound_array.shape) > 1:
                    sound_array = np.mean(sound_array, axis=1)

        num_frames = int(duration * fps)
        samples_per_frame = int(audio_fps / fps)

        # Calculate volume envelope (RMS) per video frame
        raw_amps = []
        for i in range(num_frames):
            start_idx = max(0, int(i * samples_per_frame - samples_per_frame))
            end_idx = min(len(sound_array), int(i * samples_per_frame + samples_per_frame))
            if start_idx < end_idx:
                amp = np.sqrt(np.mean(sound_array[start_idx:end_idx]**2))
            else:
                amp = 0.0
            raw_amps.append(amp)

        # Normalize amplitudes to 0..1 range
        max_amp = max(raw_amps) if raw_amps else 1.0
        if max_amp == 0:
            max_amp = 1.0
        amps = [min(1.0, a / max_amp) for a in raw_amps]

        # Apply simple low-pass exponential smoothing
        smooth_amps = []
        cur = 0.0
        alpha = 0.35  # Smoothing factor
        for a in amps:
            cur = alpha * a + (1.0 - alpha) * cur
            smooth_amps.append(cur)

        # Set up a fixed pool of pseudorandom frequencies/phases for the
        # equalizer bars. Frequency spread widened (was 6-16) so adjacent
        # bars dance noticeably out of sync — fixes the "all bars look the
        # same height" complaint from the May 2026 smoke render.
        num_bars = 24
        random.seed(42)  # Maintain deterministic visual look across runs
        freqs = [random.uniform(3, 22) for _ in range(num_bars)]
        phases = [random.uniform(0, 2 * np.pi) for _ in range(num_bars)]
        # Per-bar height multiplier: gives some bars a "voice" and some a
        # "background" role. Without this every bar trends to the same
        # average height once the amp envelope is applied.
        bar_scales = [random.uniform(0.55, 1.3) for _ in range(num_bars)]

        width = 1080
        height = 1920
        # Positioned just above the karaoke subtitles (subtitles are around y=1400)
        y_pos = 1260

        def _render_rgba(t: float) -> np.ndarray:
            """Compose the RGBA frame for time ``t`` once. Both the RGB and
            mask make_frame closures call this — caching is overkill given
            moviepy already memoises identical timestamps."""
            frame_idx = min(num_frames - 1, int(t * fps))
            amp = smooth_amps[frame_idx] if frame_idx < len(smooth_amps) else 0.0

            img = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            draw = ImageDraw.Draw(img)

            bar_w = 12
            gap = 8
            total_w = num_bars * bar_w + (num_bars - 1) * gap
            start_x = (width - total_w) // 2

            # Glow shadow layer
            shadow = Image.new("RGBA", (width, height), (0, 0, 0, 0))
            sdraw = ImageDraw.Draw(shadow)

            # Pre-compute heights once per frame — both the shadow loop and
            # the foreground loop need the same values. Shared list also
            # guarantees the glow exactly matches the white core.
            heights = []
            for i in range(num_bars):
                # Wider sin amplitude (0.2..1.0) so quiet moments still
                # produce visible variation between bars, and per-bar scale
                # gives each bar a stable personality.
                bar_factor = 0.2 + 0.8 * np.abs(np.sin(t * freqs[i] + phases[i]))
                # Max-height bumped 130 -> 180 px so the equaliser reads at
                # a glance even on a phone screen.
                heights.append(max(10, int(180 * amp * bar_factor * bar_scales[i])))

            for i, bar_h in enumerate(heights):
                x = start_x + i * (bar_w + gap)
                y1 = y_pos - bar_h // 2
                y2 = y_pos + bar_h // 2
                # Neon cyan shadow glow
                sdraw.rounded_rectangle([x, y1, x + bar_w, y2], radius=4, fill=(0, 240, 255, 180))

            # Heavier blur (was 5 -> 9) so the glow halo is actually visible
            # after NVENC compression at cq=23.
            img.alpha_composite(shadow.filter(ImageFilter.GaussianBlur(9)))

            # Draw white core foreground bars
            for i, bar_h in enumerate(heights):
                x = start_x + i * (bar_w + gap)
                y1 = y_pos - bar_h // 2
                y2 = y_pos + bar_h // 2
                draw.rounded_rectangle([x, y1, x + bar_w, y2], radius=4, fill=(255, 255, 255, 240))

            return np.array(img)

        # moviepy's CompositeVideoClip rejects RGBA frames (would crash with
        # "could not broadcast (H, W, 4) into (H, W, 3)"). Split the RGBA
        # canvas into an RGB clip + an ``ismask=True`` clip carrying the
        # alpha channel as floats in [0, 1]. ``set_mask`` glues them so the
        # transparent areas around the bars stay see-through.
        #
        # Single-frame cache: moviepy's iter_frames driver pulls the RGB
        # frame and then immediately the mask for the SAME ``t`` from the
        # paired clips. Without the cache the heavy PIL render runs twice
        # per output frame — same regression we just fixed in vignette_glow.
        import functools

        @functools.lru_cache(maxsize=32)
        def _rgba_for(t: float) -> np.ndarray:
            return _render_rgba(t)

        def make_frame_rgb(t):
            return _rgba_for(t)[:, :, :3]

        def make_frame_mask(t):
            return _rgba_for(t)[:, :, 3].astype("float32") / 255.0

        mask_clip = VideoClip(make_frame_mask, ismask=True, duration=duration)
        return VideoClip(make_frame_rgb, duration=duration).set_mask(mask_clip)
    except Exception as e:
        logger.error(f"Failed to generate audio waveform: {e}")
        return None
