#!/usr/bin/env python3
"""Prepare static MP4/H.264 and WebM/VP9 variants for GitHub Pages.

Original videos remain exclusively in git source. Only optimized variants are deployed.
Dependencies: Python 3, ffmpeg, ffprobe (available on GitHub hosted Ubuntu runners).
"""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import shutil
import subprocess
import sys
from urllib.parse import quote

VERSION = 'negar-webm-v1-crf28-vp9-36-max960-fps24'


def execute(command: list[str]) -> None:
    subprocess.run(command, check=True)


def probe(file: Path) -> dict:
    result = subprocess.run([
        'ffprobe', '-v', 'error', '-select_streams', 'v:0',
        '-show_entries', 'stream=width,height,avg_frame_rate',
        '-of', 'json', str(file),
    ], check=True, capture_output=True, text=True)
    streams = json.loads(result.stdout).get('streams', [])
    if not streams:
        raise ValueError(f'No video stream: {file}')
    return streams[0]


def sha256_file(file: Path) -> str:
    digest = hashlib.sha256()
    with file.open('rb') as fd:
        for chunk in iter(lambda: fd.read(1024 * 1024), b''):
            digest.update(chunk)
    return digest.hexdigest()


def optimize(file: Path, dest_mp4: Path, dest_webm: Path) -> None:
    info = probe(file)
    fps_value = info.get('avg_frame_rate') or '24/1'
    try:
        num, den = (float(x) for x in fps_value.split('/'))
        fps = num / den if den else 24
    except (ValueError, ZeroDivisionError):
        fps = 24
    if not 0 < fps < 240:
        fps = 24
    filters = [
        # Never upscale, preserve aspect ratio, keep dimensions even.
        "scale=w='min(960,iw)':h='min(960,ih)':force_original_aspect_ratio=decrease:force_divisible_by=2",
        'format=yuv420p',
    ]
    if fps > 24.1:
        filters.append('fps=24')
    vf = ','.join(filters)
    common = [
        'ffmpeg', '-hide_banner', '-loglevel', 'error', '-nostdin', '-y',
        '-i', str(file), '-map', '0:v:0', '-map', '0:a:0?',
        '-vf', vf, '-map_metadata', '-1', '-map_chapters', '-1',
    ]
    dest_mp4.parent.mkdir(parents=True, exist_ok=True)
    execute(common + [
        '-c:v', 'libx264', '-preset', 'veryfast', '-crf', '28',
        '-pix_fmt', 'yuv420p', '-movflags', '+faststart',
        '-c:a', 'aac', '-b:a', '64k',
        str(dest_mp4),
    ])
    execute(common + [
        '-c:v', 'libvpx-vp9', '-b:v', '0', '-crf', '36',
        '-deadline', 'good', '-cpu-used', '5', '-row-mt', '1',
        '-threads', '4', '-c:a', 'libopus', '-b:a', '64k',
        str(dest_webm),
    ])
    # Make sure both outputs are real videos before caching or publishing.
    probe(dest_mp4)
    probe(dest_webm)


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument('--source', default='videos')
    parser.add_argument('--destination', default='_site/videos')
    parser.add_argument('--cache', default='.cache/negar-webmedia')
    parser.add_argument('--baseurl', default='/Portfolio')
    args = parser.parse_args()
    source = Path(args.source)
    destination = Path(args.destination)
    cache = Path(args.cache)
    if not source.is_dir():
        raise SystemExit(f'Missing video source directory: {source}')

    # The Jekyll build excludes the original videos, but keep other files from
    # that folder (some images might have been uploaded to /videos by the CMS).
    destination.mkdir(parents=True, exist_ok=True)
    for file in source.rglob('*'):
        if file.is_file() and file.suffix.lower() != '.mp4':
            target = destination / file.relative_to(source)
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(file, target)

    cache.mkdir(parents=True, exist_ok=True)
    manifest: dict[str, object] = {'version': 1, 'encoder': VERSION, 'files': {}}
    entries = manifest['files']
    total_raw = total_mp4 = total_webm = 0
    source_files = sorted(f for f in source.rglob('*') if f.is_file() and f.suffix.lower() == '.mp4')
    if not source_files:
        raise SystemExit('No source MP4 files found. Refusing empty gallery deployment.')
    for index, file in enumerate(source_files, 1):
        relative = file.relative_to(source)
        name = relative.as_posix()
        digest = hashlib.sha256(f'{VERSION}:{sha256_file(file)}'.encode()).hexdigest()
        cached_mp4 = cache / f'{digest}.mp4'
        cached_webm = cache / f'{digest}.webm'
        if not (cached_mp4.exists() and cached_mp4.stat().st_size and cached_webm.exists() and cached_webm.stat().st_size):
            print(f'[{index}/{len(source_files)}] Encoding {name}', flush=True)
            # Temporary output avoids caching a partial file after failed ffmpeg.
            temp_mp4 = cache / f'{digest}.tmp.mp4'
            temp_webm = cache / f'{digest}.tmp.webm'
            optimize(file, temp_mp4, temp_webm)
            temp_mp4.replace(cached_mp4)
            temp_webm.replace(cached_webm)
        else:
            print(f'[{index}/{len(source_files)}] Using cached variants for {name}', flush=True)

        target_mp4 = destination / relative
        target_webm = target_mp4.with_suffix('.webm')
        target_mp4.parent.mkdir(parents=True, exist_ok=True)
        shutil.copy2(cached_mp4, target_mp4)
        use_webm = cached_webm.stat().st_size < cached_mp4.stat().st_size
        if use_webm:
            shutil.copy2(cached_webm, target_webm)
        else:
            target_webm.unlink(missing_ok=True)
        total_raw += file.stat().st_size
        total_mp4 += target_mp4.stat().st_size
        total_webm += cached_webm.stat().st_size
        stem = relative.with_suffix('').as_posix()
        base = args.baseurl.rstrip('/') + '/videos/'
        mp4_url = base + quote(name, safe='/')
        webm_url = base + quote(stem + '.webm', safe='/')
        # Include WebM only if it saves bandwidth. Fallback MP4 always exists.
        entries[name] = {
            'mp4': mp4_url,
            'webm': webm_url if use_webm else None,
            'original_bytes': file.stat().st_size,
            'mp4_bytes': target_mp4.stat().st_size,
            'webm_bytes': cached_webm.stat().st_size,
        }

    manifest_file = destination.parent / 'assets' / 'video-manifest.json'
    manifest_file.parent.mkdir(parents=True, exist_ok=True)
    manifest_file.write_text(json.dumps(manifest, ensure_ascii=False, separators=(',', ':')), encoding='utf-8')
    print(f'Encoded {len(source_files)} source MP4 files: original {total_raw/1e6:.2f} MB, '
          f'optimized MP4 {total_mp4/1e6:.2f} MB, WebM {total_webm/1e6:.2f} MB', flush=True)
    print(f'Manifest: {manifest_file}', flush=True)


if __name__ == '__main__':
    main()
