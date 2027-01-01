#!/bin/zsh
# Writes the music and the small sounds from the film's own timing.
set -e; cd "$(dirname "$0")/.."; mkdir -p out
node -e 'require("esbuild").buildSync({entryPoints:["tools/events.ts"],bundle:true,platform:"node",outfile:"out/events.cjs",logLevel:"error"})'
node out/events.cjs > out/events.json
"${PY:-python3}" tools/score.py out/events.json public/score.wav 0.62
