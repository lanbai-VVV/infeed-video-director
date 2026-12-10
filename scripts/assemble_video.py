#!/usr/bin/env python3
"""Assemble local video clips and optional narration without overwriting inputs."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import tempfile
from fractions import Fraction

BIN = Path.home() / '.codex' / 'skills' / 'video-analysis' / 'tools' / 'ffmpeg' / 'bin'
DEFAULT_FFMPEG = BIN / ('ffmpeg.exe' if os.name == 'nt' else 'ffmpeg')
DEFAULT_FFPROBE = BIN / ('ffprobe.exe' if os.name == 'nt' else 'ffprobe')


def probe(executable: Path, source: Path) -> dict:
    if not source.is_file():
        raise ValueError(f'Input file does not exist: {source}')
    result = subprocess.run(
        [str(executable), '-v', 'error', '-show_streams', '-show_format', '-of', 'json', str(source)],
        capture_output=True, text=True, encoding='utf-8', errors='replace', check=False,
    )
    if result.returncode:
        raise ValueError(f'Could not inspect {source.name}: {result.stderr.strip()[:500]}')
    try:
        return json.loads(result.stdout)
    except json.JSONDecodeError as exc:
        raise ValueError(f'Invalid media metadata for {source.name}.') from exc


def positive_duration(data: dict, preferred_stream: dict | None = None) -> float:
    for candidate in ((preferred_stream or {}).get('duration'), data.get('format', {}).get('duration')):
        try:
            duration = float(candidate)
            if math.isfinite(duration) and duration > 0:
                return duration
        except (TypeError, ValueError):
            pass
    raise ValueError('Media has no usable duration.')


def clip_details(ffprobe: Path, source: Path) -> dict:
    data = probe(ffprobe, source)
    video = next((s for s in data.get('streams', []) if s.get('codec_type') == 'video'), None)
    if not video:
        raise ValueError(f'No video stream in {source.name}.')
    width, height = int(video.get('width', 0)), int(video.get('height', 0))
    if width < 2 or height < 2 or width % 2 or height % 2:
        raise ValueError(f'Video dimensions must be positive and even: {source.name}.')
    rate = video.get('avg_frame_rate') or video.get('r_frame_rate') or '24/1'
    try:
        fps = Fraction(rate)
        if fps <= 0 or fps > 120:
            raise ValueError
    except (ValueError, ZeroDivisionError):
        fps = Fraction(24, 1)
    return {'path': source, 'duration': positive_duration(data, video), 'width': width, 'height': height,
            'fps': fps, 'has_audio': any(s.get('codec_type') == 'audio' for s in data.get('streams', []))}


def volume(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('Volume must be numeric.') from exc
    if not math.isfinite(number) or not 0 <= number <= 2:
        raise argparse.ArgumentTypeError('Volume must be between 0 and 2.')
    return number


def nonnegative(value: str) -> float:
    try:
        number = float(value)
    except ValueError as exc:
        raise argparse.ArgumentTypeError('Offset must be numeric.') from exc
    if not math.isfinite(number) or number < 0:
        raise argparse.ArgumentTypeError('Offset must be a non-negative number.')
    return number


def build_command(ffmpeg: Path, clips: list[dict], narration: Path | None, output: Path,
                  native_volume: float, voice_volume: float, offset: float) -> list[str]:
    width, height, fps = clips[0]['width'], clips[0]['height'], clips[0]['fps']
    command = [str(ffmpeg), '-hide_banner', '-loglevel', 'error', '-nostdin', '-y']
    for clip in clips:
        command += ['-i', str(clip['path'])]
    next_index = len(clips)
    silent_indexes = {}
    for index, clip in enumerate(clips):
        if not clip['has_audio']:
            silent_indexes[index] = next_index
            next_index += 1
            command += ['-f', 'lavfi', '-t', f"{clip['duration']:.6f}", '-i', 'anullsrc=channel_layout=stereo:sample_rate=48000']
    voice_index = None
    if narration:
        voice_index = next_index
        command += ['-i', str(narration)]

    filters = []
    for index, clip in enumerate(clips):
        duration = f"{clip['duration']:.6f}"
        filters.append(
            f'[{index}:v:0]trim=duration={duration},setpts=PTS-STARTPTS,'
            f'fps={fps.numerator}/{fps.denominator},scale={width}:{height}:force_original_aspect_ratio=decrease,'
            f'pad={width}:{height}:(ow-iw)/2:(oh-ih)/2,setsar=1,format=yuv420p[v{index}]'
        )
        audio_index = index if clip['has_audio'] else silent_indexes[index]
        filters.append(
            f'[{audio_index}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,'
            f'apad,atrim=duration={duration},asetpts=PTS-STARTPTS[a{index}]'
        )
    concat_inputs = ''.join(f'[v{i}][a{i}]' for i in range(len(clips)))
    filters.append(f'{concat_inputs}concat=n={len(clips)}:v=1:a=1[video][native]')
    if voice_index is not None:
        delay_ms = round(offset * 1000)
        filters.append(f'[native]volume={native_volume:.6f}[bed]')
        filters.append(
            f'[{voice_index}:a:0]aresample=48000,aformat=sample_fmts=fltp:channel_layouts=stereo,'
            f'volume={voice_volume:.6f},adelay={delay_ms}:all=1,apad[voice]'
        )
        filters.append('[bed][voice]amix=inputs=2:duration=first:dropout_transition=0:normalize=0,alimiter=limit=0.95[audio]')
    else:
        filters.append(f'[native]volume={native_volume:.6f}[audio]')
    command += ['-filter_complex', ';'.join(filters), '-map', '[video]', '-map', '[audio]',
                '-c:v', 'libx264', '-preset', 'medium', '-crf', '19', '-c:a', 'aac', '-b:a', '192k',
                '-movflags', '+faststart', '-t', f"{sum(c['duration'] for c in clips):.6f}", str(output)]
    return command


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--clips', nargs='+', required=True, type=Path, help='Ordered local video clips')
    parser.add_argument('--narration', type=Path, help='Optional separately generated narration')
    parser.add_argument('--out', required=True, type=Path, help='New MP4 output file')
    parser.add_argument('--native-volume', type=volume, help='Native audio volume, 0–2; defaults to 0 with narration, 1 without')
    parser.add_argument('--voice-volume', type=volume, default=1.0)
    parser.add_argument('--narration-offset', type=nonnegative, default=0.0, help='Narration start in seconds')
    parser.add_argument('--ffmpeg', type=Path, default=DEFAULT_FFMPEG)
    parser.add_argument('--ffprobe', type=Path, default=DEFAULT_FFPROBE)
    args = parser.parse_args()

    out = args.out.resolve()
    if out.suffix.lower() != '.mp4':
        raise ValueError('Output must be a new .mp4 file.')
    if out.exists():
        raise ValueError(f'Output already exists: {out.name}.')
    if not args.ffmpeg.is_file() or not args.ffprobe.is_file():
        raise ValueError('FFmpeg or FFprobe is unavailable.')
    clips = [clip_details(args.ffprobe, item.resolve()) for item in args.clips]
    ratio = clips[0]['width'] / clips[0]['height']
    if any(abs(item['width'] / item['height'] - ratio) > 0.01 for item in clips[1:]):
        raise ValueError('Video clips have different aspect ratios; choose a consistent layout before assembly.')
    total = sum(item['duration'] for item in clips)
    narration = args.narration.resolve() if args.narration else None
    if narration:
        data = probe(args.ffprobe, narration)
        audio_stream = next((s for s in data.get('streams', []) if s.get('codec_type') == 'audio'), None)
        if not audio_stream:
            raise ValueError('Narration file has no audio stream.')
        if args.narration_offset + positive_duration(data, audio_stream) > total + 0.001:
            raise ValueError('Narration exceeds video duration; adjust the script or timeline before assembly.')
    native = args.native_volume if args.native_volume is not None else (0.0 if narration else 1.0)
    out.parent.mkdir(parents=True, exist_ok=True)
    fd, temp_name = tempfile.mkstemp(prefix='.infeed-render-', suffix='.mp4', dir=out.parent)
    os.close(fd)
    temp = Path(temp_name)
    try:
        command = build_command(args.ffmpeg, clips, narration, temp, native, args.voice_volume, args.narration_offset)
        result = subprocess.run(command, capture_output=True, text=True, encoding='utf-8', errors='replace', check=False)
        if result.returncode:
            raise RuntimeError(f'Video assembly failed: {result.stderr.strip()[-1800:]}')
        result_meta = probe(args.ffprobe, temp)
        streams = result_meta.get('streams', [])
        if not any(s.get('codec_type') == 'video' for s in streams) or not any(s.get('codec_type') == 'audio' for s in streams):
            raise RuntimeError('Finished file is missing a video or audio stream.')
        output_duration = positive_duration(result_meta)
        if abs(output_duration - total) > max(0.25, 2 / float(clips[0]['fps'])):
            raise RuntimeError(f'Finished duration {output_duration:.2f}s differs from expected {total:.2f}s.')
        # Exclusive creation prevents replacement even if another process creates the target during rendering.
        created_output = False
        try:
            with out.open('xb') as target, temp.open('rb') as source:
                created_output = True
                shutil.copyfileobj(source, target)
        except FileExistsError as exc:
            raise ValueError(f'Output appeared during rendering: {out.name}.') from exc
        except OSError:
            # Only remove the file this process created, never an existing user file.
            if created_output and out.exists():
                out.unlink()
            raise
        print(json.dumps({'output': str(out), 'duration_seconds': output_duration,
                          'clips': len(clips), 'narration': bool(narration),
                          'width': clips[0]['width'], 'height': clips[0]['height']}, ensure_ascii=False))
        return 0
    finally:
        temp.unlink(missing_ok=True)


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, RuntimeError, OSError) as exc:
        print(str(exc), file=sys.stderr)
        sys.exit(1)
