"""Landing page — what the dashboard opens on."""

import streamlit as st

from backend import config
from backend import storage
from backend import ui

ui.page_head(
    f"{config.APP_ICON} {config.APP_NAME}",
    eyebrow="Samfunnstrender i Norge",
    lead=(
        "En Streamlit-app som viser samfunnstrender i Norge. Bygget med "
        "streamlit-template og Python-wrapperen for SSB."
    ),
)

frontpage = config.ROOT / "assets" / "frontpage.png"
if frontpage.exists():
    st.image(str(frontpage))
    st.caption("Bildet er generert med OpenAI.")

st.subheader("Kilder")
st.markdown(
    "- **Data:** Statistisk sentralbyrå (SSB), "
    "[Statistikkbanken](https://www.ssb.no/statbank). Hver side oppgir "
    "SSB-tabellnummeret øverst.\n"
    "- **SSB-wrapper:** [ssb_statistikkbanken](https://github.com/Manteplante/ssb_statistikkbanken), "
    "en Python-wrapper for SSBs PxWebApi og KLASS-klassifikasjonene, brukt til å "
    "hente alle tabellene her.\n"
    "- **Bygget på:** [pxwebpy](https://pypi.org/project/pxwebpy/), som tar seg av "
    "HTTP-forespørsler, oppdeling av spørringer og mellomlagring under wrapperen."
)
