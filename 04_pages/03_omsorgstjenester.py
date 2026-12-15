"""Omsorgstjenester — reads `omsorg_bistandsbehov`, built by `delivery.omsorg_bistandsbehov()`.

SSB table 12292: hjemmetjenestebrukere med omfattende bistandsbehov, in four
age bands, for the kommuner and fylker that exist under today's boundaries.
"""

import plotly.express as px
import streamlit as st

from backend import charts
from backend import storage
from backend import ui

REGION = "KOKkommuneregion0000"
LEVELS = ("Landet", "Fylke", "Kommune")

ui.page_head(
    "🏥 Omsorgstjenester",
    eyebrow="SSB 12292",
    lead="Hjemmetjenestebrukere med omfattende bistandsbehov, etter aldersgruppe.",
)

df = storage.load("omsorg_bistandsbehov")

if df.empty:
    st.info(
        f"Ingen `omsorg_bistandsbehov`-tabell ennå. Leser fra `{storage.describe()}` — "
        "kjør `make pipeline`, eller se Hjem for oppsett."
    )
    st.stop()

# Row order is the band order the notebook saved, so the bands stay in SSB's
# own sequence rather than sorting `80 år og over` in front of `67-79 år`.
band_order = list(df["aldersgruppe"].drop_duplicates())

# ── Slicers ───────────────────────────────────────────────────────────────────
available = [level for level in LEVELS if level in set(df["region_level"])]
level = st.sidebar.selectbox("Regionnivå", available, index=0)

scope = df[df["region_level"] == level]

if level == "Kommune":
    counties = ["Alle fylker"] + sorted(scope["fylke"].dropna().unique())
    county = st.sidebar.selectbox("Fylke", counties, index=0)
    if county != "Alle fylker":
        scope = scope[scope["fylke"] == county]

regions = sorted(scope[REGION].dropna().unique())
region = st.sidebar.selectbox("Region", regions, index=0)

# Four bands, four hues — the colour channel carries the measure, so the region
# above is a single pick rather than a multiselect.
bands = st.sidebar.multiselect("Aldersgruppe", band_order, default=band_order)

first, last = int(df["year"].min()), int(df["year"].max())
start, end = st.sidebar.slider("År", first, last, (first, last))

shown = scope[
    (scope[REGION] == region)
    & scope["aldersgruppe"].isin(bands)
    & scope["year"].between(start, end)
]

if shown.empty:
    st.info(
        f"Ingen tall for `{region}` i {start}–{end} for valgte aldersgrupper. "
        "En region har bare tall fra året dagens inndeling trådte i kraft — "
        "reformene i 2020 og 2024 er grunnen til at de tidligste årene har få tall."
    )
    st.stop()

# ── Where the selection landed ────────────────────────────────────────────────
closing_year = int(shown["year"].max())
closing = shown[shown["year"] == closing_year].set_index("aldersgruppe")

for column, band in zip(st.columns(len(bands)), [b for b in band_order if b in bands]):
    value = closing["value"].get(band)
    column.metric(f"{band} — {closing_year}", f"{value:,.0f}" if value is not None else "—")

st.plotly_chart(
    charts.style(
        px.line(
            shown.sort_values("year"),
            x="year",
            y="value",
            color="aldersgruppe",
            color_discrete_sequence=charts.PALETTE,
            # The full band order, so deselecting a band leaves the rest their hue.
            category_orders={"aldersgruppe": band_order},
            markers=True,
            title=f"Hjemmetjenestebrukere med omfattende bistandsbehov — {region} ({start}–{end})",
            labels={"year": "År", "value": "Brukere", "aldersgruppe": "Aldersgruppe"},
        )
    ),
    width="stretch",
)

st.caption(
    "«67 år og over» er summen av «67–79 år» og «80 år og over». Ikke legg "
    "sammen alle aldersgruppene, da telles de eldste to ganger. Bare kommuner "
    "og fylker som finnes i dag vises, med dagens navn."
)

with st.expander("Vis data"):
    st.dataframe(
        shown[[REGION, "fylke", "aldersgruppe", "year", "value"]],
        width="stretch",
        hide_index=True,
    )
