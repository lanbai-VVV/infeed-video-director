#!/usr/bin/env python3
"""Apply an approved JSON list of timed text or image overlays locally."""
from __future__ import annotations

import argparse
import json
import math
import os
from pathlib import Path
import shutil
import subprocess
import sys
import uuid

ENGINE = Path.home() / '.codex' / 'skills' / 'ffmpeg-skill' / 'scripts' / 'overlay.py'
MEDIA_BIN = Path.home() / '.codex' / 'skills' / 'video-analysis' / 'tools' / 'ffmpeg' / 'bin'
POSITIONS = {'top-left', 'top', 'top-right', 'left', 'center', 'right', 'bottom-left', 'bottom', 'bottom-right'}


def number(value, name, minimum, maximum):
    if isinstance(value, bool):
        raise ValueError(f'{name} must be numeric')
    try:
        n = float(value)
    except (TypeError, ValueError) as exc:
        raise ValueError(f'{name} must be numeric') from exc
    if not math.isfinite(n) or not minimum <= n <= maximum:
        raise ValueError(f'{name} is outside the allowed range')
    return n


def probe(path, env):
    result = subprocess.run([str(MEDIA_BIN / 'ffprobe.exe'), '-v', 'error', '-protocol_whitelist',
                             'file,pipe', '-show_format', '-show_streams', '-of', 'json', str(path)],
                            capture_output=True, text=True, encoding='utf-8', errors='replace', env=env)
    if result.returncode:
        raise RuntimeError('Could not inspect video: ' + result.stderr[-600:])
    return json.loads(result.stdout)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--video', required=True, type=Path)
    parser.add_argument('--plan', required=True, type=Path, help='UTF-8 JSON with an overlays array')
    parser.add_argument('--out', required=True, type=Path, help='New MP4; never overwritten')
    parser.add_argument('--work-dir', required=True, type=Path, help='Existing writable directory for temporary files')
    parser.add_argument('--engine', type=Path, default=ENGINE, help='Override upstream overlay.py for testing')
    parser.add_argument('--allow-first-audio', action='store_true', help='Explicitly allow keeping only first track')
    args = parser.parse_args()
    video, plan, out, work, engine = (p.resolve() for p in (args.video, args.plan, args.out, args.work_dir, args.engine))
    if not engine.is_file():
        raise ValueError('ffmpeg-skill overlay.py is unavailable; verify its global installation')
    if not video.is_file() or not plan.is_file() or not work.is_dir():
        raise ValueError('Video, plan or working directory is missing')
    if out.exists() or out.suffix.lower() != '.mp4' or not out.parent.is_dir():
        raise ValueError('Output must be a new .mp4 in an existing directory')
    if not (MEDIA_BIN / 'ffmpeg.exe').is_file() or not (MEDIA_BIN / 'ffprobe.exe').is_file():
        raise ValueError('Local FFmpeg tools are unavailable')
    raw = json.loads(plan.read_text(encoding='utf-8-sig'))
    layers = raw.get('overlays') if isinstance(raw, dict) else None
    if not isinstance(layers, list) or not 1 <= len(layers) <= 20:
        raise ValueError('Plan must contain 1–20 overlays')
    env = os.environ.copy()
    env['PATH'] = str(MEDIA_BIN) + os.pathsep + env.get('PATH', '')
    metadata = probe(video, env)
    streams = metadata.get('streams', [])
    if not any(s.get('codec_type') == 'video' for s in streams):
        raise ValueError('Input lacks a video stream')
    audio_count = sum(s.get('codec_type') == 'audio' for s in streams)
    if audio_count > 1 and not args.allow_first_audio:
        raise ValueError('Input has multiple audio tracks; first-track-only requires explicit approval')
    duration = number(metadata.get('format', {}).get('duration'), 'duration', 0.001, 86400)
    commands = []
    for i, item in enumerate(layers, 1):
        if not isinstance(item, dict):
            raise ValueError(f'Overlay {i} must be an object')
        kind = item.get('type')
        start = number(item.get('start'), f'overlay {i} start', 0, duration)
        end = number(item.get('end'), f'overlay {i} end', 0, duration)
        if end <= start:
            raise ValueError(f'Overlay {i} end must be after start')
        position = item.get('position', 'bottom')
        if not isinstance(position, str) or (position not in POSITIONS and not __import__('re').fullmatch(r'-?\d+,-?\d+', position)):
            raise ValueError(f'Overlay {i} position invalid')
        options = ['--position', position, '--start', str(start), '--end', str(end)]
        if kind == 'text':
            text = item.get('text')
            if not isinstance(text, str) or not text or '\0' in text:
                raise ValueError(f'Overlay {i} text invalid')
            size = int(number(item.get('font_size', 40), 'font_size', 8, 300))
            font = item.get('font_file')
            fp = Path(font).expanduser().resolve() if font else Path('C:/Windows/Fonts/arial.ttf')
            if not fp.is_file():
                raise ValueError(f'Overlay {i} font missing')
        elif kind == 'image':
            image = Path(item.get('image', '')).expanduser()
            image = (plan.parent / image).resolve() if not image.is_absolute() else image.resolve()
            if not image.is_file():
                raise ValueError(f'Overlay {i} image missing')
            options += ['--image', str(image)]
            if 'scale' in item:
                options += ['--scale', str(int(number(item['scale'], 'scale', 1, 7680)))]
        else:
            raise ValueError(f'Overlay {i} type must be text or image')
        if 'fade' in item:
            options += ['--fade', str(number(item['fade'], 'fade', 0, (end-start)/2))]
        if 'opacity' in item:
            options += ['--opacity', str(number(item['opacity'], 'opacity', 0, 1))]
        commands.append((options, {'text': text, 'font': fp, 'size': size, 'box': bool(item.get('box', False))} if kind == 'text' else None))
    temp = work / ('ad-overlay-' + uuid.uuid4().hex)
    temp.mkdir()
    if temp.resolve().parent != work:
        raise ValueError('Temporary directory is outside the specified work directory')
    try:
        env['TEMP'] = env['TMP'] = str(temp)
        current = video
        for i, (options, text_spec) in enumerate(commands, 1):
            if text_spec:
                try:
                    from PIL import Image, ImageDraw, ImageFont
                except ImportError as exc:
                    raise RuntimeError('Pillow is required for literal text rendering') from exc
                font = ImageFont.truetype(str(text_spec['font']), text_spec['size'])
                canvas = Image.new('RGBA', (1, 1))
                draw = ImageDraw.Draw(canvas)
                left, top, right, bottom = draw.multiline_textbbox((0, 0), text_spec['text'], font=font, stroke_width=1)
                canvas = Image.new('RGBA', (max(1, right-left+20), max(1, bottom-top+20)), (0, 0, 0, 0))
                draw = ImageDraw.Draw(canvas)
                if text_spec['box']:
                    draw.rectangle((0, 0, canvas.width-1, canvas.height-1), fill=(0, 0, 0, 180))
                draw.multiline_text((10-left, 10-top), text_spec['text'], font=font, fill='white', stroke_width=1, stroke_fill='black')
                graphic = temp / f'text-{i:02d}.png'
                canvas.save(graphic)
                options = ['--image', str(graphic), *options]
            dest = temp / f'layer-{i:02d}.mp4'
            cmd = [sys.executable, str(engine), str(current), *options, '--json-brief', '-o', str(dest)]
            result = subprocess.run(cmd, capture_output=True, text=True, encoding='utf-8', errors='replace', env=env)
            if result.returncode or not dest.is_file():
                raise RuntimeError(f'Overlay {i} failed: {(result.stderr or result.stdout)[-1200:]}')
            current = dest
        result_meta = probe(current, env)
        out_audio = sum(s.get('codec_type') == 'audio' for s in result_meta.get('streams', []))
        out_duration = number(result_meta.get('format', {}).get('duration'), 'output duration', 0.001, 86400)
        if (audio_count and not out_audio) or abs(out_duration-duration) > 0.25:
            raise RuntimeError('Final video is missing required audio or has an unexpected duration')
        created = False
        try:
            with out.open('xb') as dest, current.open('rb') as src:
                created = True
                shutil.copyfileobj(src, dest)
        except Exception:
            if created:
                out.unlink(missing_ok=True)
            raise
    finally:
        shutil.rmtree(temp)
    print(json.dumps({'output': str(out), 'layers': len(commands), 'duration_seconds': out_duration,
                      'source_audio_tracks': audio_count, 'output_audio_tracks': out_audio,
                      'limitations': ['each layer re-encodes video', 'only first audio track retained',
                                      'no motion tracking', 'text appearance requires visual inspection']}, ensure_ascii=False))
    return 0


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(1)
