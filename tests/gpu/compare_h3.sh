#!/usr/bin/env bash
# Keep the two native cadences by repeating whole frames on a 48 fps timeline.
set -eu
if [ "$#" -ne 3 ]; then
    echo "Uso: $0 wan.mp4 h3.mp4 comparacao.mp4" >&2
    exit 2
fi

check_take() {
    local actual
    actual=$(ffprobe -v error -select_streams v:0 -show_entries stream=width,height,r_frame_rate -of csv=p=0 "$1")
    if [ "$actual" != "$2" ]; then
        echo "Entrada inesperada em $1 ($actual), esperado $2." >&2
        exit 1
    fi
}

check_take "$1" '832,480,16/1'
check_take "$2" '864,480,24/1'
panel='fps=48,pad=864:532:(ow-iw)/2:52:color=0x141619'
label='fontcolor=white:fontsize=25:x=18:y=10'
ffmpeg -nostdin -loglevel error -n -i "$1" -i "$2" \
    -filter_complex "[0:v]$panel,drawtext=text='Wan 2.2 A14B Q4   /   16 fps':$label[v0];[1:v]$panel,drawtext=text='MiniMax H3 W6A8   /   24 fps':$label[v1];[v0][v1]hstack=shortest=1[v]" \
    -map '[v]' -map 1:a:0 -c:a aac -shortest -threads 4 -c:v libx264 \
    -crf 14 -pix_fmt yuv420p -movflags +faststart "$3"
