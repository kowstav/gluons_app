#!/bin/zsh
# Renders the film in six parts side by side, one browser tab each, then joins them with the sound.
set -e; cd "$(dirname "$0")/.."; FF="${FF:-ffmpeg}" out="${OUT:-out}" n=437; mkdir -p "$out"
[ -f public/score.wav ] || zsh tools/sound.sh
node tools/render.mjs bundle "$out/site" > /dev/null
pids=()
for i in 0 1 2 3 4 5; do PORT=$((3100+i)) node tools/render.mjs "$out/site" "$out/$i.mp4" $((i*n)) $((i*n+n-1)) "${SCALE:-1}" "${BLUR:-1}" & pids+=($!); done
for pid in $pids; do wait $pid; done
for i in 0 1 2 3 4 5; do echo "file '$i.mp4'"; done > "$out/parts.txt"
"$FF" -v error -y -f concat -safe 0 -i "$out/parts.txt" -i public/score.wav -c:v copy -af alimiter=limit=0.8:attack=3:release=60:level=false -ar 48000 -c:a aac -b:a 256k -shortest -movflags +faststart "$out/film.mp4"
echo "$out/film.mp4"
