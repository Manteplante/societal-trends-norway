"""Befolkningsendringer — reads `befolkning_endringer`, built by `delivery.befolkning_endringer()`.

SSB table 06913: befolkning 1. januar and the year's births, deaths and moves,
per fylke and kommune, from 2024 — the first year today's administrative units
existed.
"""

import plotly.express as px
import streamlit as st

from backend import charts
from backend import regions
from backend import storage
from backend import ui

NATURAL = {"levendefodte": "Levendefødte", "dode": "Døde", "fodselsoverskudd": "Fødselsoverskudd"}
MOVES = {"innflyttinger": "Innflyttinger", "utflyttinger": "Utflyttinger", "folketilvekst": "Folketilvekst"}

ui.page_head(
    "🔄 Befolkningsendringer",
    eyebrow="SSB 06913",
    lead="Befolkning og endringer, etter region og år.",
)

df = storage.load("befolkning_endringer")

if df.empty:
    st.info(
        f"Ingen `befolkning_endringer`-tabell ennå. Leser fra `{storage.describe()}` — "
        "kjør `make pipeline`, eller se Hjem for oppsett."
    )
    st.stop()

# ── Slicers ───────────────────────────────────────────────────────────────────
shown, region = regions.pick(df)

first, last = int(df["year"].min()), int(df["year"].max())
if first < last:
    start, end = st.sidebar.slider("År", first, last, (first, last))
    shown = shown[shown["year"].between(start, end)]

shown = shown.sort_values("year")

if shown.empty:
    st.info(f"Ingen tall for {region} i valgt periode.")
    st.stop()

# ── Births and deaths ─────────────────────────────────────────────────────────
natural = shown.rename(columns=NATURAL)

st.plotly_chart(
    charts.style(
        px.line(
            natural,
            x="year",
            y=list(NATURAL.values()),
            color_discrete_sequence=charts.PALETTE,
            markers=True,
            title=f"Levendefødte, døde og fødselsoverskudd — {region}",
            labels={"year": "År", "value": "Personer", "variable": ""},
        )
    ),
    width="stretch",
)

# ── Moves ─────────────────────────────────────────────────────────────────────
moves = shown.rename(columns=MOVES)

st.plotly_chart(
    charts.style(
        px.line(
            moves,
            x="year",
            y=list(MOVES.values()),
            color_discrete_sequence=charts.PALETTE,
            markers=True,
            title=f"Inn- og utflytting og folketilvekst — {region}",
            labels={"year": "År", "value": "Personer", "variable": ""},
        )
    ),
    width="stretch",
)

st.caption(
    "Befolkning 1. januar ligger ett år foran endringene: siste år har "
    "folketall, men ennå ingen fødsler, dødsfall eller flyttinger. For Hele "
    "landet er inn- og utflyttinger inn- og utvandring. Kun år med dagens "
    "fylkes- og kommuneinndeling (fra 2024)."
)

with st.expander("Vis data"):
    st.dataframe(
        shown[["region", "year", "befolkning_1_januar", *NATURAL, *MOVES]],
        width="stretch",
        hide_index=True,
    )
