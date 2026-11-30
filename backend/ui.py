"""The page masthead the anthropology web app uses: eyebrow, serif title, lead.

    ui.style()                                     # once, in app.py
    ui.page_head("💰 Lavinntekt", eyebrow="SSB 06947", lead="Personer i …")

Colours and fonts come from `.streamlit/config.toml`. The CSS here styles only this
module's own classes — never Streamlit's internal DOM, which changes between releases.
"""

from __future__ import annotations

from html import escape

import streamlit as st

CSS = """
<style>
.page-head { margin: 0 0 1.75rem; }
.page-head .eyebrow {
  margin: 0 0 0.6rem;
  font-size: 0.72rem;
  font-weight: 500;
  letter-spacing: 0.16em;
  text-transform: uppercase;
  color: #9a5236;
}
.page-head h1 {
  margin: 0;
  padding: 0;
  font-family: "Fraunces", Georgia, serif;
  font-size: clamp(2.2rem, 6vw, 3.1rem);
  font-weight: 340;
  line-height: 1.1;
  letter-spacing: -0.015em;
  color: #2a2723;
}
.page-head .lead {
  max-width: 44rem;
  margin: 0.9rem 0 0;
  font-size: 1.05rem;
  line-height: 1.6;
  color: #6f685f;
}
.page-head .eyebrow, .page-head h1, .page-head .lead { text-wrap: balance; }
</style>
"""


def style() -> None:
    """The masthead's CSS. Call once per run, from app.py."""
    st.html(CSS)


def page_head(title: str, *, eyebrow: str = "", lead: str = "") -> None:
    """A small accent label, the page title in Fraunces, one muted line about it."""
    parts = ['<header class="page-head">']
    if eyebrow:
        parts.append(f'<p class="eyebrow">{escape(eyebrow)}</p>')
    parts.append(f"<h1>{escape(title)}</h1>")
    if lead:
        parts.append(f'<p class="lead">{escape(lead)}</p>')
    parts.append("</header>")
    st.html("".join(parts))
