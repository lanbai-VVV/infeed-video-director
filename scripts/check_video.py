#!/usr/bin/env python3
"""Create local technical checks and sampled visual evidence for one video."""
from __future__ import annotations

import argparse
import json
import math
import re
import subprocess
import sys
from pathlib import Path

from assemble_video import DEFAULT_FFMPEG, DEFAULT_FFPROBE, positive_duration


def ratio_value(value: str) -> float:
    try:
        width, height = value.split(':', 1)
        result = float(width) / float(height)
        if not math.isfinite(result) or result <= 0:
            raise ValueError
        return result
    except (ValueError, ZeroDivisionError) as exc:
        raise argparse.ArgumentTypeError('Ratio must be positive WIDTH:HEIGHT.') from exc


def positive_float(value: str) -> float:
    try:
        result = float(value)
        if not math.isfinite(result) or result <= 0:
            raise ValueError
        return result
    except ValueError as exc:
        raise argparse.ArgumentTypeError('Value must be a positive number.') from exc


def positive_int(value: str) -> int:
    try:
        result = int(value)
        if result <= 0:
            raise ValueError
        return result
    except ValueError as exc:
        raise argparse.ArgumentTypeError('Value must be a positive integer.') from exc


def run(command: list[str]) -> subprocess.CompletedProcess[str]:
    return subprocess.run(command, capture_output=True, text=True,
                          encoding='utf-8', errors='replace', check=False)


def probe_local(executable: Path, source: Path) -> dict:
    result = run([str(executable), '-v', 'error', '-protocol_whitelist', 'file,pipe',
                  '-show_streams', '-show_format', '-of', 'json', str(source)])
    if result.returncode:
        raise ValueError(f'Could not inspect {source.name}: {result.stderr.strip()[:500]}')
    return json.loads(result.stdout)


def inspection(args: argparse.Namespace) -> int:
    source = args.input.resolve()
    output = args.output.resolve()
    if not source.is_file():
        raise ValueError(f'Input file not found: {source}')
    if not args.ffmpeg.is_file() or not args.ffprobe.is_file() or not args.prepare.is_file():
        raise ValueError('Local FFmpeg, FFprobe or video-analysis preparation script is unavailable.')
    if output.exists():
        raise ValueError(f'Output directory already exists: {output}')
    data = probe_local(args.ffprobe, source)
    streams = data.get('streams', [])
    video = next((s for s in streams if s.get('codec_type') == 'video'
                  and not s.get('disposition', {}).get('attached_pic')), None)
    if not video:
        raise ValueError('Input has no video stream.')
    duration = positive_duration(data, video)
    for moment in args.extra_time:
        if not math.isfinite(moment) or not 0 <= moment < duration:
            raise ValueError(f'Extra time must be in [0, {duration:.3f}).')
    width, height = int(video.get('width', 0)), int(video.get('height', 0))
    rotation = next((item.get('rotation', 0) for item in video.get('side_data_list', [])
                     if 'rotation' in item), 0)
    if abs(float(rotation)) % 180 == 90:
        width, height = height, width
    if width <= 0 or height <= 0:
        raise ValueError('Video dimensions are unavailable.')
    audio = [s for s in streams if s.get('codec_type') == 'audio']
    output.mkdir(parents=True, exist_ok=False)
    checks: list[dict] = []
    alerts: list[str] = []

    def check(name: str, passed: bool, detail: str) -> None:
        checks.append({'name': name, 'status': 'pass' if passed else 'fail', 'detail': detail})

    check('video_stream', True, f'{width}x{height}; {duration:.3f}s')
    if args.expect_duration is not None:
        delta = abs(duration - args.expect_duration)
        check('duration', delta <= args.duration_tolerance,
              f'expected {args.expect_duration:.3f}s; measured {duration:.3f}s; tolerance {args.duration_tolerance:.3f}s')
    if args.ratio is not None:
        measured_ratio = width / height
        check('aspect_ratio', abs(measured_ratio - args.ratio) <= max(0.01, args.ratio * 0.01),
              f'expected {args.ratio:.4f}; measured {measured_ratio:.4f}')
    if args.min_width is not None:
        check('minimum_width', width >= args.min_width, f'minimum {args.min_width}px; measured {width}px')
    if args.min_height is not None:
        check('minimum_height', height >= args.min_height, f'minimum {args.min_height}px; measured {height}px')
    if args.expect_audio:
        check('audio_stream', bool(audio), f'{len(audio)} audio stream(s) found')
    elif not audio:
        alerts.append('No audio stream; verify whether silence is intended.')

    decode = run([str(args.ffmpeg), '-hide_banner', '-nostdin', '-v', 'error', '-xerror',
                  '-protocol_whitelist', 'file,pipe', '-i', str(source), '-map', '0:v:0',
                  '-map', '0:a:0?', '-f', 'null', '-'])
    check('decode', decode.returncode == 0,
          'video and available first audio stream decoded' if decode.returncode == 0
          else decode.stderr.strip()[-1000:] or 'decode failed')

    if audio:
        volume = run([str(args.ffmpeg), '-hide_banner', '-nostdin', '-nostats', '-v', 'info',
                      '-protocol_whitelist', 'file,pipe', '-i', str(source), '-map', '0:a:0',
                      '-af', 'silencedetect=noise=-45dB:d=0.5,volumedetect', '-f', 'null', '-'])
        if volume.returncode:
            alerts.append('Audio level and silence scan failed; inspect audio separately.')
            if args.expect_audio:
                check('audio_signal', False, 'audio level scan failed')
        else:
            peak = re.search(r'max_volume:\s*([^\s]+)\s*dB', volume.stderr)
            if peak:
                alerts.append(f'Measured peak: {peak.group(1)} dBFS; levels do not prove speech or sync.')
            if args.expect_audio:
                try:
                    audible = bool(peak) and float(peak.group(1)) > -70.0
                except ValueError:
                    audible = False
                check('audio_signal', audible,
                      f'peak {peak.group(1)} dBFS' if peak else 'audio level unavailable')
            starts = re.findall(r'silence_start:\s*([0-9.]+)', volume.stderr)
            ends = re.findall(r'silence_end:\s*([0-9.]+)', volume.stderr)
            intervals = [(float(start), float(ends[i]) if i < len(ends) else duration)
                         for i, start in enumerate(starts)]
            for start, end in intervals:
                alerts.append(f'Possible quiet interval {start:.2f}–{end:.2f}s; may be intentional.')

    frame_count = max(12, min(48, math.ceil(duration * 2) + 1))
    evidence = output / 'evidence'
    command = [sys.executable, str(args.prepare), '--input', str(source), '--output', str(evidence),
               '--frames', str(frame_count), '--focus-opening', '--no-audio']
    for moment in args.extra_time:
        command += ['--extra-time', str(moment)]
    prepared = run(command)
    manifest_path = evidence / 'manifest.json'
    manifest = json.loads(manifest_path.read_text(encoding='utf-8')) if manifest_path.is_file() else {}
    extraction_ok = prepared.returncode == 0 and manifest.get('state') == 'complete' and bool(manifest.get('frames'))
    detail = (f"{len(manifest.get('frames', []))} sampled frames" if extraction_ok
              else (prepared.stderr.strip()[-1000:] or 'frame extraction failed'))
    check('visual_evidence', extraction_ok, detail)
    checks_failed = any(item['status'] == 'fail' for item in checks)
    report = {
        'source': str(source), 'duration_seconds': duration, 'width': width, 'height': height,
        'audio_streams': len(audio), 'technical_status': 'fail' if checks_failed else 'pass',
        'overall_status': 'pending_content_review', 'checks': checks, 'alerts': alerts,
        'manifest': str(manifest_path) if manifest_path.exists() else None,
        'contact_sheet': manifest.get('contact_sheet'),
        'not_automatically_verified': ['content matches brief', 'character and environment',
                                       'continuous motion', 'speech and pronunciation', 'lip sync'],
    }
    (output / 'inspection.json').write_text(json.dumps(report, ensure_ascii=False, indent=2), encoding='utf-8')
    lines = ['# 视频检查记录', '', f'- 文件：{source}', f'- 技术检查：{"未通过" if checks_failed else "通过"}',
             '- 内容验收：待核验（技术检查通过不等于内容通过）',
             f'- 抽帧记录：{manifest_path if manifest_path.exists() else "未生成"}', '', '## 技术检查', '']
    lines += [f"- {item['name']}：{'通过' if item['status'] == 'pass' else '未通过'}；{item['detail']}" for item in checks]
    lines += ['', '## 提示（需结合内容判断）', ''] + ([f'- {alert}' for alert in alerts] if alerts else ['- 无自动提示。'])
    lines += ['', '## 按需求逐项复核', '',
              '- 待核验：场景、角色、参考素材、肢体与环境接触、画面文字及动态表现。',
              '- 待核验：对白内容、说话人、发音及口型同步；静音区间和音轨存在不能证明合格。',
              '- 待核验：对照需求的交付内容、时间分配、剪辑点与最终版本。',
              '', '记录实际查看的时间及证据；抽帧不代表逐帧观看。修复后复查并更新状态。', '']
    lines += ['## 信息流短视频复核（适用时）', '',
              '按实际片长记录时间码、可见动作与声音。只检查片段时标出它在全片中的位置。', '',
              '- [ ] 首帧与静音前 3 秒最先看见什么，哪个变化让人想往下看？',
              '- [ ] 开声后多了什么线索，下一段怎样推进？最可能划走的时段和改法是什么？',
              '- [ ] 品牌何时首次出现，产品作用何时看得懂，行动提示在哪里（如有）？',
              '- [ ] 哪个动作或声音回应了开场？缺少播放证据的项目保留待核验。', '']
    (output / 'quality-check.md').write_text('\n'.join(lines), encoding='utf-8')
    print(json.dumps({'technical_status': report['technical_status'], 'overall_status': report['overall_status'],
                      'report': str(output / 'quality-check.md'), 'contact_sheet': report['contact_sheet']},
                     ensure_ascii=False))
    return 1 if checks_failed else 0


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument('--input', required=True, type=Path, help='Authorized local video')
    parser.add_argument('--output', required=True, type=Path, help='New evidence directory; never overwritten')
    parser.add_argument('--expect-duration', type=positive_float, help='Expected duration in seconds')
    parser.add_argument('--duration-tolerance', type=positive_float, default=0.2)
    parser.add_argument('--ratio', type=ratio_value, help='Expected display aspect ratio, e.g. 9:16')
    parser.add_argument('--min-width', type=positive_int, help='Minimum display width in pixels')
    parser.add_argument('--min-height', type=positive_int, help='Minimum display height in pixels')
    parser.add_argument('--expect-audio', action='store_true', help='Require an audio stream')
    parser.add_argument('--extra-time', type=float, action='append', default=[], help='Additional inspection time')
    parser.add_argument('--ffmpeg', type=Path, default=DEFAULT_FFMPEG)
    parser.add_argument('--ffprobe', type=Path, default=DEFAULT_FFPROBE)
    parser.add_argument('--prepare', type=Path, default=Path.home() / '.codex' / 'skills' / 'video-analysis' / 'scripts' / 'prepare_video.py')
    return inspection(parser.parse_args())


if __name__ == '__main__':
    try:
        sys.exit(main())
    except (ValueError, RuntimeError, OSError, json.JSONDecodeError) as error:
        print(str(error), file=sys.stderr)
        sys.exit(2)
