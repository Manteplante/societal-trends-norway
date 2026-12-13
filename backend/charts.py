"""Chart styling the pages share — one palette, one layout pass.

Pages draw with `plotly.express`; this module only decides how the result
looks, so a change here lands on every chart at once.

The eight hues are an earthy categorical order drawn to sit with the app's
terracotta accent (#9a5236): slot 1 is a brighter terracotta, so a lone series
already wears the house colour. The order was chosen by running every
permutation through the dataviz validator against the paper surface and keeping
the one with the widest worst-case adjacent separation: lightness band and
chroma floor pass, adjacent colour-vision ΔE ≥ 12.1 (target 8), normal-vision
ΔE ≥ 15.5, and **all eight clear 3:1 contrast on the paper** (lowest: clay,
3.13). Charts sit on the app's warm paper (`SURFACE`, = `backgroundColor` in
`.streamlit/config.toml`, which pins a light theme; `05_tests/test_theme.py`
keeps them equal). Two consequences the pages have to honour:

- **Hues are assigned in order and never cycled.** A ninth series would repeat
  the first hue, so pages cap their series count at `SERIES_LIMIT`. Pass
  `color_discrete_sequence=PALETTE` *and* a `category_orders` entry listing at
  most `SERIES_LIMIT` categories: plotly maps colour by position in that list,
  so a longer list silently wraps back to the first hue. Keeping the list
  stable is also what stops a filter from repainting the series that survive
  it — colour follows the entity, not its rank.
- **Re-validate before changing a hue or the order.** The separation figures
  above hold for *adjacent* slots in this order only; swapping two entries can
  put a near-identical pair side by side. Every page also keeps its table in
  the "Vis data" expander, so no number is reachable by colour alone.
"""

from __future__ import annotations

from typing import Iterable, Optional

PALETTE = [
    "#b5532f",  # terracotta
    "#00918a",  # teal
    "#ad7a12",  # ochre
    "#2f6aa8",  # fjord blue
    "#5d7f3a",  # moss
    "#8a4a7c",  # plum
    "#c7786a",  # clay
    "#a83a3a",  # brick
]

SERIES_LIMIT = len(PALETTE)

# The anthropology web app's tokens. INK_MUTED is darker than its #7a736a
# (4.41:1 here) so 13px tick labels clear 4.5:1 — it measures 5.18:1.
SURFACE = "#faf8f4"  # paper
GRID = "#efeae1"
AXIS = "#e7e1d7"  # hairline
INK = "#2a2723"
INK_MUTED = "#6f685f"
HEADING_FONT = "Fraunces, Georgia, serif"  # served by the app, see config.toml
# config.toml's `font = "sans-serif"` is Streamlit's Source Sans; plotly would
# otherwise fall back to its own Open Sans and the charts would read foreign.
BODY_FONT = '"Source Sans", "Source Sans Pro", "Source Sans 3", sans-serif'


def _floats(values) -> list[float]:
    """The real numbers in a trace's x or y — empty for a date or category axis."""
    numbers = []
    for value in values if values is not None else ():
        try:
            number = float(value)
        except (TypeError, ValueError):
            continue
        if number == number:  # drops NaN
            numbers.append(number)
    return numbers


def _whole_number_ticks(fig, axis: str, tickformat: str) -> None:
    """Integer tick labels on a numeric axis, never a decimal.

    Left alone when the axis holds dates or categories. `dtick=1` is forced on a
    narrow range because plotly's automatic ticks would otherwise step in
    fractions and, once formatted as integers, print the same label twice.
    """
    # `or []` would test a numpy array for truthiness, which raises — hence the
    # explicit None check on each trace's array.
    values = []
    for trace in fig.data:
        series = getattr(trace, axis, None)
        if series is not None:
            values.extend(series)
    numbers = _floats(values)
    if not numbers:
        return

    update = fig.update_xaxes if axis == "x" else fig.update_yaxes
    update(tickformat=tickformat)
    if max(numbers) - min(numbers) < 5:
        update(dtick=1)


def cap(names: Iterable[str]) -> list[str]:
    """At most `SERIES_LIMIT` series — past that the palette would repeat a hue."""
    return list(names)[:SERIES_LIMIT]


def style(fig, *, area: bool = False, max_xticks: Optional[int] = None):
    """Recessive grid and axes, thin marks, one tooltip listing every series.

    `max_xticks` caps the labels on a categorical x axis. Plotly labels every
    category by default, which collides once there are more than a dozen or so.
    """
    fig.update_layout(
        colorway=PALETTE,
        plot_bgcolor=SURFACE,
        paper_bgcolor=SURFACE,
        font=dict(family=BODY_FONT, color=INK_MUTED, size=13),
        title=dict(font=dict(color=INK, size=19, family=HEADING_FONT, weight=450), x=0, xanchor="left"),
        # Legend above the plot, so identity is never carried by colour alone.
        # A lone series needs no legend box — the title already names it.
        showlegend=len(fig.data) > 1,
        legend=dict(orientation="h", yanchor="bottom", y=1.02, xanchor="left", x=0, title_text=""),
        margin=dict(t=90, r=24, b=48, l=64),
        hovermode="x unified",  # the crosshair finds the x, every series reads out
        # The tooltip is a paper card with a hairline, not plotly's dark box.
        hoverlabel=dict(bgcolor=SURFACE, bordercolor=AXIS, font=dict(family=BODY_FONT, color=INK, size=13)),
        # Bars: a rounded data end (square at the baseline) and air between
        # categories, so a column never fills its slot.
        barcornerradius=4,
        bargap=0.35,
    )
    fig.update_xaxes(showgrid=False, showline=True, linecolor=AXIS, ticks="outside", tickcolor=AXIS)
    if max_xticks:
        fig.update_xaxes(tickmode="auto", nticks=max_xticks)
    fig.update_yaxes(showgrid=True, gridcolor=GRID, zeroline=False, showline=False)
    # Subplot titles are annotations; give them the chart title's ink and face.
    fig.update_annotations(font=dict(family=HEADING_FONT, color=INK, size=15))

    # Whole numbers on both axes: thousands separators on the measure, none on
    # the x axis, where a numeric axis is always a year (2015, never 2,015).
    _whole_number_ticks(fig, "y", ",d")
    _whole_number_ticks(fig, "x", "d")

    if area:
        # A 2px surface gap between stacked fills, so the bands read as separate
        # shapes instead of one continuous block. Plotly derives an area's fill
        # from its line colour, so the hue has to be pinned to `fillcolor` first
        # — whitening the line on its own would render every band white.
        for trace in fig.data:
            hue = trace.fillcolor or trace.line.color
            trace.update(fillcolor=hue, line=dict(width=2, color=SURFACE))
    else:
        # Line and scatter traces only — a bar has no `line` and would raise.
        # The 2px paper ring keeps a marker legible where it crosses a line.
        fig.update_traces(
            line=dict(width=2),
            marker=dict(size=8, line=dict(width=2, color=SURFACE)),
            selector=dict(type="scatter"),
        )

    # A 2px paper gap between touching bars — stacked segments and grouped
    # neighbours alike — so they read as separate marks rather than one block.
    fig.update_traces(marker_line=dict(width=2, color=SURFACE), selector=dict(type="bar"))

    return fig
