"""The theme in `.streamlit/config.toml` and the chart styling must agree.

They are two copies of the same tokens, one for Streamlit's widgets and one for
plotly, and drift between them shows up as quiet visual bugs rather than errors:
stacked areas separated by stripes of the wrong colour, or native charts drawn
with a palette that was never validated.
"""

import tomllib
from pathlib import Path

from backend import charts

ROOT = Path(__file__).resolve().parents[1]
CONFIG = tomllib.loads((ROOT / ".streamlit" / "config.toml").read_text(encoding="utf-8"))
THEME = CONFIG["theme"]


def test_charts_draw_on_the_page_background():
    # The 2px gap between stacked area bands is painted in SURFACE.
    assert THEME["backgroundColor"].lower() == charts.SURFACE.lower()


def test_native_charts_use_the_validated_palette():
    assert [c.lower() for c in THEME["chartCategoricalColors"]] == [c.lower() for c in charts.PALETTE]


def test_theme_is_pinned_light():
    # The palette is validated on a light surface only.
    assert THEME["base"] == "light"


def test_every_font_face_is_served_by_the_app():
    assert CONFIG["server"]["enableStaticServing"] is True
    for face in THEME.get("fontFaces", []):
        url = face["url"]
        assert url.startswith("app/static/"), url
        assert (ROOT / "static" / url.removeprefix("app/static/")).is_file(), url
