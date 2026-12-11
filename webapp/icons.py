"""Pixel icons drawn by hand, one cell at a time: "#" is the outline (white), "o" the fill (coloured by the
template: dust grade, warm or cool), "+" the same colour, fainter. Each becomes two SVG paths with horizontal runs merged, drawn at one cell
per CSS pixel (components.css `.icon-px`)."""

from __future__ import annotations

SPRITES = {
    # fine dust: particles packed in a hexagon, biggest in the middle and fading to single dots at the rim
    "dust": (
        "....+...+...+....",
        ".................",
        ".................",
        "..+..oo...oo..+..",
        ".....oo...oo.....",
        ".................",
        "........o........",
        "+..oo..ooo..oo..+",
        "...oo...o...oo...",
        ".................",
        ".....oo...oo.....",
        "..+..oo...oo..+..",
        ".................",
        ".................",
        "....+...+...+....",
    ),
    # temperature: an upright thermometer with four ticks beside the stem
    "temp": (
        "....##......",
        "...#..#.....",
        "...#..#.##..",
        "...#..#.....",
        "...#..#.....",
        "...#..#.##..",
        "...#oo#.....",
        "...#oo#.....",
        "...#oo#.##..",
        "...#oo#.....",
        "...#oo#.....",
        "...#oo#.##..",
        "..##oo##....",
        ".#oooooo#...",
        ".#oooooo#...",
        ".#oooooo#...",
        "..#oooo#....",
        "...####.....",
    ),
}


def _paths(rows: tuple[str, ...]) -> dict[str, str]:
    d = {"#": "", "o": "", "+": ""}
    for y, row in enumerate(rows):
        x = 0
        while x < len(row):
            c, n = row[x], 1
            while x + n < len(row) and row[x + n] == c:
                n += 1
            if c in d:
                d[c] += f"M{x} {y}h{n}v1h-{n}z"
            x += n
    return d


ICONS = {k: dict(w=len(v[0]), h=len(v), line=(p := _paths(v))["#"], fill=p["o"], soft=p["+"]) for k, v in SPRITES.items()}
