#!/usr/bin/env bash
# See3CAM でノズル付近を録画しながら pid.py g ... を実行し、切り出した一覧画像を作る
# 使い方: ./clip.sh 名前 G-code...
set -euo pipefail
cd "$(dirname "$0")"
name=$1; shift
mkdir -p camera
ffmpeg -loglevel error -f v4l2 -input_format uyvy422 -video_size 1920x1080 -framerate 15 -i /dev/video8 \
  -c:v libx264 -preset veryfast -crf 23 -y "camera/$name.mp4" &
rec=$!
sleep 2
uv run -q pid.py g "$@" | grep -E '> G1|T:|!!' | tail -4 || true
sleep 1
kill -INT $rec; wait $rec || true
d=$(ffprobe -v error -show_entries format=duration -of csv=p=0 "camera/$name.mp4")
ffmpeg -loglevel error -i "camera/$name.mp4" -vf "fps=8/$d,crop=${CROP:-700:450:350:330},tile=4x2" -frames:v 1 -y "camera/$name-sheet.jpg"
echo "camera/$name-sheet.jpg ${d}s"
