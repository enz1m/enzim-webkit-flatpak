#!/usr/bin/env python3
"""Generate a small deterministic VP8/WebM page for the Flatpak renderer probe."""
import argparse
import base64
from pathlib import Path
import subprocess
import tempfile

p = argparse.ArgumentParser(description=__doc__)
p.add_argument('output', type=Path)
args = p.parse_args()
with tempfile.TemporaryDirectory() as directory:
    video = Path(directory) / 'sample.webm'
    subprocess.run(['ffmpeg', '-v', 'error', '-f', 'lavfi', '-i', 'color=c=green:s=64x64:r=5',
                    '-t', '1', '-an', '-c:v', 'libvpx', '-threads', '1', str(video)], check=True)
    encoded = base64.b64encode(video.read_bytes()).decode()
args.output.write_text('<!doctype html><title>WebM decoder test</title><video muted autoplay loop src="data:video/webm;base64,' + encoded + '"></video>\n')
