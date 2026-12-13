"""Landing page — what the dashboard opens on."""

import streamlit as st

from backend import config
from backend import storage
from backend import ui

ui.page_head(
    f"{config.APP_ICON} {config.APP_NAME}",
    eyebrow="Samfunnstrender i Norge",
    lead=(
        "A Streamlit app showcasing societal trends in Norway. Built with the "
        "streamlit-template and ssb python wrapper."
    ),
)

frontpage = config.ROOT / "assets" / "frontpage.png"
if frontpage.exists():
    st.image(str(frontpage))
    st.caption(
        "Image generated with OpenAI. Prompt: “Create an animated frontpage picture, "
        "using Samurai Champloo anime style but with a casual viking warrior instead of "
        "samurai, and quite minimalistic mountains and a fiord showcasing national "
        "societal insights; elderly care, population growth, health”"
    )

st.subheader("Sources")
st.markdown(
    "- **Data:** Statistisk sentralbyrå (SSB), "
    "[Statistikkbanken](https://www.ssb.no/statbank). Each page names its SSB "
    "table number at the top.\n"
    "- **SSB wrapper:** [ssb_statistikkbanken](https://github.com/Manteplante/ssb_statistikkbanken), "
    "a Python wrapper for SSB's PxWebApi and the KLASS classifications, used to "
    "fetch every table here.\n"
    "- **Built on:** [pxwebpy](https://pypi.org/project/pxwebpy/), which handles "
    "the HTTP requests, query batching and caching under the wrapper."
)
