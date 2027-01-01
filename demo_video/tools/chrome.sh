#!/bin/zsh
# Chrome drops parts of a large, layered frame when it thinks graphics memory is short. This tells it how much it may use.
exec "${CHROME:-/Applications/Google Chrome.app/Contents/MacOS/Google Chrome}" --force-gpu-mem-available-mb=${GPU_MB:-3072} "$@"
