"""Small inline-SVG line-chart helpers -- no JS charting library.

Colors are written as `style="stroke:var(--fill)"` (a real CSS property, not
an XML presentation attribute) so the chart tracks the page's light/dark
`--fill`/`--gridline`/`--card` custom properties, same tokens `chess/base.html`
defines. A single polyline is plenty for one evaluation series or one trend
series; nothing here needs a charting library.
"""

from __future__ import annotations

from typing import Optional, Sequence, Tuple


def _clamp(v: float, lo: float, hi: float) -> float:
    return max(lo, min(hi, v))


def eval_graph(evaluation_data: Sequence[Tuple[int, float]], width: int = 680, height: int = 140) -> str:
    """evaluation_data: (ply_index, eval_centipawns) pairs from GameSummary.evaluation_data
    (mate scores already encoded as +-30000ish by GameSummaryService._parse_evaluation).
    Clamped to +-1000cp (10 pawns) for a readable line -- otherwise a single mate score
    flattens every other point onto the axis.
    """
    if not evaluation_data or len(evaluation_data) < 2:
        return f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}"><rect width="{width}" height="{height}" style="fill:var(--card)"/></svg>'

    CAP = 1000.0
    pts = sorted(evaluation_data, key=lambda p: p[0])
    xs = [p[0] for p in pts]
    x_min, x_max = min(xs), max(xs)
    x_span = max(1, x_max - x_min)

    pad = 8
    plot_w = width - 2 * pad
    plot_h = height - 2 * pad

    def x_for(ply: float) -> float:
        return pad + (ply - x_min) / x_span * plot_w

    def y_for(cp: float) -> float:
        v = _clamp(cp, -CAP, CAP)
        return pad + (1 - (v + CAP) / (2 * CAP)) * plot_h

    zero_y = y_for(0)
    path_pts = " ".join(f"{x_for(p):.1f},{y_for(v):.1f}" for p, v in pts)
    last_x, last_v = pts[-1]

    return f'''<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" preserveAspectRatio="none" role="img" aria-label="Evaluation graph">
  <rect x="0" y="0" width="{width}" height="{height}" style="fill:var(--card)"/>
  <line x1="{pad}" y1="{zero_y:.1f}" x2="{width - pad}" y2="{zero_y:.1f}" style="stroke:var(--gridline);stroke-width:1"/>
  <polyline points="{path_pts}" style="fill:none;stroke:var(--fill);stroke-width:2" stroke-linejoin="round" stroke-linecap="round"/>
  <circle cx="{x_for(last_x):.1f}" cy="{y_for(last_v):.1f}" r="3" style="fill:var(--fill)"/>
</svg>'''


def trend_line(points: Sequence[Tuple[float, float]], width: int = 680, height: int = 140,
               y_min: Optional[float] = None, y_max: Optional[float] = None,
               color_var: str = "--fill") -> str:
    """points: (x, y) pairs, x ascending (e.g. a game index). Used for the /stats
    accuracy/CPL-over-time charts.
    """
    if not points:
        return f'<svg viewBox="0 0 {width} {height}" width="100%" height="{height}"><rect width="{width}" height="{height}" style="fill:var(--card)"/></svg>'
    if len(points) == 1:
        points = [points[0], (points[0][0] + 1, points[0][1])]

    xs = [p[0] for p in points]
    ys = [p[1] for p in points]
    x_min, x_max = min(xs), max(xs)
    x_span = max(1e-9, x_max - x_min)
    y_lo = y_min if y_min is not None else min(ys)
    y_hi = y_max if y_max is not None else max(ys)
    if y_hi - y_lo < 1e-9:
        y_hi = y_lo + 1.0

    pad = 8
    plot_w = width - 2 * pad
    plot_h = height - 2 * pad

    def x_for(x: float) -> float:
        return pad + (x - x_min) / x_span * plot_w

    def y_for(y: float) -> float:
        return pad + (1 - (y - y_lo) / (y_hi - y_lo)) * plot_h

    path_pts = " ".join(f"{x_for(x):.1f},{y_for(y):.1f}" for x, y in points)
    last_x, last_y = points[-1]

    return f'''<svg viewBox="0 0 {width} {height}" width="100%" height="{height}" preserveAspectRatio="none" role="img" aria-label="Trend chart">
  <rect x="0" y="0" width="{width}" height="{height}" style="fill:var(--card)"/>
  <polyline points="{path_pts}" style="fill:none;stroke:var({color_var});stroke-width:2" stroke-linejoin="round" stroke-linecap="round"/>
  <circle cx="{x_for(last_x):.1f}" cy="{y_for(last_y):.1f}" r="3" style="fill:var({color_var})"/>
</svg>'''
