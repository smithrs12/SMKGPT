# === Imports (consolidated) ===
import sys, os

from common.compat_streamlit import st
from streamlit_autorefresh import st_autorefresh

import os, uuid, threading, traceback, json, time, secrets, base64
from pathlib import Path
from datetime import datetime, timezone, date, timedelta
import time
import pandas as pd
import numpy as np
import matplotlib.pyplot as plt
import redis

from urllib.parse import urlencode, urlparse

# Alpaca
from alpaca_trade_api.rest import REST
import alpaca_trade_api as tradeapi  # optional

# App / common
from common import api_manager
from common.utils.key_utils import redis_key
from common.trading_state import trading_state
from common.utils.logger import logger
from common.subscription_manager import subscription_manager
from common.config import config, set_user_id
from common.utils.redis_cache import get_redis_client

# Optional integrations
from common.utils.providers import load_providers, save_providers
from common.utils.news_client import newsapi_get_json
from common.utils.finnhub_client import finnhub_get_json

# Cookies (optional)
try:
    from streamlit_cookies_manager import EncryptedCookieManager
except Exception:
    EncryptedCookieManager = None

# Local dashboard helpers
from dashboard_data import (
    get_live_pnl,
    get_equity_curve,
    get_watchlist as _dd_get_watchlist,
    get_open_positions as _dd_get_open_positions,
    get_trade_logs as _dd_get_trade_logs,
    normalize_trade_log_df as _normalize_trade_logs,
)

# Auth
from auth import (
    authenticate_user_with_reason, create_user_with_reason,
    login_user, logout_user, get_current_user_id,
    get_user_data, update_user_data, check_auth_health
)

redis_client = get_redis_client()

# === Page Configuration (must be the first Streamlit call) ===
from pathlib import Path
import base64
import os

# ===== Feature flags / diagnostics =====
SHOW_ADMIN_DIAGNOSTICS = False  # flip True only when debugging Worker/Stripe blocks

# --- Where to look for the logo ---
# --- Logo helpers ---
# --- Logo + Favicon utilities (place ABOVE any other st.* calls) -------------
from io import BytesIO

# --- Logo + Favicon utilities (place ABOVE any other st.* calls) -------------
import os, base64, mimetypes, hashlib
def _logo_candidates():
    """
    Search common locations (case-sensitive) plus env overrides.
    Supports nested app.py (e.g., /services/web/app.py) with /assets at repo root.
    """
    here = Path(__file__).resolve().parent
    cwd  = Path.cwd()
    env = os.getenv("APP_LOGO") or os.getenv("LOGO_PATH")

    roots = []

    def _add_root(r: Path):
        if not r:
            return
        if r not in roots:
            roots.append(r)

    # Direct roots
    _add_root(here)
    _add_root(cwd)

    # Walk up parents to catch top-level /assets
    for p in ([here] + list(here.parents)[:6] + [cwd] + list(cwd.parents)[:6]):
        _add_root(p)
        _add_root(p / "assets")
        _add_root(p / "static")
        _add_root(p / "public")
        _add_root(p / "images")

    # Legacy repo subfolder variants (kept for compatibility)
    for p in (here, cwd):
        _add_root(p / "DayTrader" / "assets")
        _add_root(p / "Daytrader" / "assets")

    names = [
        "logo.png", "logo.svg",
        "favicon.png", "favicon.ico",
        "brand.png",
        "logo.jpg", "logo.jpeg",
    ]

    out = []
    if env:
        out.append(Path(env).expanduser().resolve())

    for r in roots:
        for n in names:
            out.append((r / n).resolve())

    # de-dupe while preserving order
    seen, uniq = set(), []
    for p in out:
        if p not in seen:
            seen.add(p)
            uniq.append(p)
    return uniq

def _guess_mime_from_path(p: Path):
    mime, _ = mimetypes.guess_type(p.as_posix())
    if mime:
        return mime
    return {
        ".png": "image/png",
        ".svg": "image/svg+xml",
        ".ico": "image/x-icon",
        ".jpg": "image/jpeg",
        ".jpeg": "image/jpeg",
    }.get(p.suffix.lower(), "image/png")

def _find_logo(return_debug=False):
    debug_lines = []
    for p in _logo_candidates():
        try:
            debug_lines.append(f"check {p} → exists={p.exists()} is_file={p.is_file()}")
            if p.exists() and p.is_file():
                bs = p.read_bytes()
                mime = _guess_mime_from_path(p)
                out = {"bytes": bs, "mime": mime, "path": str(p), "debug": debug_lines}
                # Prefer PIL Image for page_icon when not SVG
                try:
                    if mime != "image/svg+xml":
                        from PIL import Image  # optional
                        out["icon_obj"] = Image.open(BytesIO(bs))
                    else:
                        out["icon_obj"] = bs  # Streamlit accepts bytes for favicons
                except Exception as e:
                    out["debug"].append(f"PIL open failed: {e} (using bytes)")
                    out["icon_obj"] = bs
                return out if return_debug else out
        except Exception as e:
            debug_lines.append(f"error checking {p}: {e}")
    # fallback emoji
    out = {"icon_obj": "📈", "bytes": None, "mime": None, "path": None, "debug": debug_lines}
    return out if return_debug else out

def _as_streamlit_page_icon(logo_dict):
    """Return a value compatible with st.set_page_config(page_icon=...)."""
    ico = logo_dict.get("icon_obj")

    # Accept PIL Image objects or emoji strings only; avoid raw bytes.
    if ico is not None and (hasattr(ico, "save") or isinstance(ico, str)):
        return ico

    return "📈"

def _logo_data_uri(logo_dict):
    """Return data:image URL for inline <img> usage with correct MIME."""
    bs = logo_dict.get("bytes")
    mime = logo_dict.get("mime") or "image/png"
    if not bs:
        ico = logo_dict.get("icon_obj")
        if ico is not None and hasattr(ico, "save"):  # PIL image
            try:
                buf = BytesIO()
                ico.save(buf, format="PNG")
                bs = buf.getvalue()
                mime = "image/png"
            except Exception:
                bs = None
    if not bs:
        return None
    b64 = base64.b64encode(bs).decode("ascii")
    return f"data:{mime};base64,{b64}"

_logo = _find_logo(return_debug=True)

# === Page Configuration (must be the first Streamlit call) ===
try:
    st.set_page_config(
        page_title="SMKGPT Day Trader",
        page_icon=_as_streamlit_page_icon(_logo),
        layout="wide",
        initial_sidebar_state="expanded",
    )
except Exception:
    # If something already wrote to the page, Streamlit won't allow changing page_config.
    pass

# Extra favicon injection (reliable): update parent document <head> via component script
try:
    _uri = _logo_data_uri(_logo)
    if _uri:
        digest = hashlib.md5((_logo.get("bytes") or b"")).hexdigest()[:8] if _logo.get("bytes") else "0"
        _mime = _logo.get("mime") or "image/png"

        import streamlit.components.v1 as components
        components.html(
            f"""
            <script>
            (function() {{
              try {{
                var doc = window.parent && window.parent.document ? window.parent.document : document;
                var head = doc.getElementsByTagName("head")[0];
                if (!head) return;

                var link = doc.querySelector("link[rel='icon']") ||
                           doc.querySelector("link[rel='shortcut icon']") ||
                           doc.createElement("link");

                link.rel = "icon";
                link.type = "{_mime}";
                link.href = "{_uri}#v={digest}";

                head.appendChild(link);
              }} catch (e) {{}}
            }})();
            </script>
            """,
            height=0,
            width=0,
        )
except Exception:
    pass

# Optional: one-time debug
if os.getenv("SHOW_LOGO_DEBUG", "0").lower() in ("1", "true", "yes", "on"):
    st.caption("Logo search:\n" + "\n".join(_logo["debug"]))

# === Visible header (data-URI only; no file-path src) ===
def render_site_banner():
    """Render the compact product bar used across authenticated pages."""
    data_uri = _logo_data_uri(_logo)
    logo_html = (
        f"<img src='{data_uri}' alt='SMKGPT logo' />"
        if data_uri
        else "<div class='smk-logo-fallback'>S</div>"
    )
    st.markdown(
        f"""
        <div class="smk-topbar">
          <div class="smk-brand-lockup">
            {logo_html}
            <div>
              <div class="smk-brand-name">SMKGPT</div>
              <div class="smk-brand-subtitle">AI DAY TRADING COMMAND CENTER</div>
            </div>
          </div>
          <div class="smk-topbar-chip">
            <span class="smk-live-dot"></span>
            AI trading workspace
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

# BEGIN PATCH: Base UI CSS (cards, sidebar titles, spacing)
def inject_base_css():
    """Apply the SMKGPT command-center visual system without changing app logic."""
    css = r"""
    <style>
      :root {
        --smk-bg: #05080d;
        --smk-panel: #08131f;
        --smk-panel-2: #0b1724;
        --smk-panel-3: #0e1c2b;
        --smk-border: rgba(148, 163, 184, 0.14);
        --smk-border-strong: rgba(148, 163, 184, 0.24);
        --smk-text: #e8eef6;
        --smk-muted: #8291a5;
        --smk-green: #34d399;
        --smk-red: #fb7185;
        --smk-amber: #fbbf24;
        --smk-blue: #38bdf8;
      }

      html, body, [data-testid="stAppViewContainer"], .stApp {
        background: var(--smk-bg) !important;
        color: var(--smk-text) !important;
      }

      [data-testid="stHeader"] {
        background: rgba(5, 8, 13, 0.88) !important;
        backdrop-filter: blur(14px);
      }

      [data-testid="stToolbar"], #MainMenu, footer {
        visibility: hidden;
      }

      .block-container {
        max-width: 1680px;
        padding-top: 1.15rem !important;
        padding-bottom: 3rem !important;
        padding-left: 1.35rem !important;
        padding-right: 1.35rem !important;
      }

      h1, h2, h3, h4, h5, h6, p, label, span, div {
        color: inherit;
      }

      a { color: var(--smk-blue); }

      /* Sidebar */
      [data-testid="stSidebar"] {
        background: #07111c !important;
        border-right: 1px solid var(--smk-border) !important;
      }

      [data-testid="stSidebar"] > div:first-child {
        padding-top: 1rem;
      }

      .smk-sidebar-brand {
        display: flex;
        align-items: center;
        gap: 11px;
        padding: 10px 8px 18px 8px;
      }

      .smk-sidebar-brand img {
        width: 42px;
        height: 42px;
        border-radius: 13px;
        object-fit: cover;
        border: 1px solid rgba(52, 211, 153, 0.28);
        background: rgba(52, 211, 153, 0.08);
      }

      .smk-sidebar-brand-name {
        font-size: 1.02rem;
        font-weight: 850;
        letter-spacing: 0.02em;
        color: #f8fafc;
      }

      .smk-sidebar-brand-sub {
        margin-top: 2px;
        font-size: 0.66rem;
        letter-spacing: 0.15em;
        color: #718197;
      }

      .sidebar-title {
        margin: 5px 8px 8px 8px;
        color: #66768b;
        font-size: 0.67rem;
        font-weight: 800;
        letter-spacing: 0.16em;
        text-transform: uppercase;
      }

      .sidebar-sub {
        color: #8492a5;
        font-size: 0.78rem;
        line-height: 1.45;
        overflow-wrap: anywhere;
      }

      .smk-sidebar-card {
        padding: 12px;
        margin-top: 10px;
        border: 1px solid var(--smk-border);
        border-radius: 15px;
        background: rgba(255,255,255,0.025);
      }

      .smk-sidebar-row {
        display: flex;
        justify-content: space-between;
        gap: 10px;
        margin-top: 8px;
        font-size: 0.76rem;
        color: #7f8da0;
      }

      .smk-sidebar-row strong {
        color: #d7e0ea;
        font-weight: 700;
        text-align: right;
      }

      [data-testid="stSidebar"] [role="radiogroup"] {
        gap: 5px;
      }

      [data-testid="stSidebar"] [role="radiogroup"] label {
        min-height: 42px;
        padding: 9px 11px !important;
        border: 1px solid transparent;
        border-radius: 12px;
        background: transparent;
        transition: all 120ms ease;
      }

      [data-testid="stSidebar"] [role="radiogroup"] label:hover {
        background: rgba(255,255,255,0.04);
        border-color: rgba(255,255,255,0.05);
      }

      [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) {
        background: rgba(52, 211, 153, 0.10);
        border-color: rgba(52, 211, 153, 0.28);
      }

      [data-testid="stSidebar"] [role="radiogroup"] label:has(input:checked) p {
        color: #72e8b8 !important;
        font-weight: 750;
      }

      [data-testid="stSidebar"] [role="radiogroup"] [data-testid="stMarkdownContainer"] p {
        font-size: 0.86rem;
        color: #a5b1c2;
      }

      [data-testid="stSidebar"] [role="radio"] > div:first-child {
        display: none;
      }

      /* Top product bar */
      .smk-topbar {
        display: flex;
        align-items: center;
        justify-content: space-between;
        gap: 18px;
        padding: 12px 15px;
        margin-bottom: 15px;
        border: 1px solid var(--smk-border);
        border-radius: 17px;
        background: rgba(11, 23, 36, 0.88);
        box-shadow: 0 12px 35px rgba(0,0,0,0.16);
      }

      .smk-brand-lockup { display: flex; align-items: center; gap: 11px; }
      .smk-brand-lockup img, .smk-logo-fallback {
        width: 36px;
        height: 36px;
        border-radius: 11px;
        object-fit: cover;
        border: 1px solid rgba(52,211,153,0.25);
      }
      .smk-logo-fallback {
        display: flex; align-items: center; justify-content: center;
        background: rgba(52,211,153,0.12); color: var(--smk-green); font-weight: 900;
      }
      .smk-brand-name { color: #f8fafc; font-weight: 850; font-size: 0.92rem; }
      .smk-brand-subtitle { color: #718197; font-size: 0.64rem; letter-spacing: 0.16em; margin-top: 1px; }
      .smk-topbar-chip {
        display: inline-flex; align-items: center; gap: 8px;
        padding: 7px 10px; border-radius: 999px;
        border: 1px solid rgba(52,211,153,0.23);
        background: rgba(52,211,153,0.07);
        color: #7ee8bb; font-size: 0.73rem; font-weight: 750;
      }
      .smk-live-dot { width: 7px; height: 7px; border-radius: 50%; background: var(--smk-green); box-shadow: 0 0 11px rgba(52,211,153,.8); }

      /* Dashboard-specific blocks */
      .smk-page-header {
        display: flex;
        justify-content: space-between;
        align-items: flex-start;
        gap: 16px;
        margin: 2px 0 16px 0;
      }
      .smk-page-eyebrow { color: var(--smk-green); font-size: 0.66rem; font-weight: 850; letter-spacing: .17em; text-transform: uppercase; }
      .smk-page-title { color: #f8fafc; font-size: 1.72rem; font-weight: 900; letter-spacing: -0.025em; margin-top: 4px; }
      .smk-page-subtitle { color: #7f8da0; font-size: 0.86rem; margin-top: 4px; }
      .smk-status-stack { display: flex; flex-wrap: wrap; justify-content: flex-end; gap: 7px; }
      .smk-chip {
        display: inline-flex; align-items: center; gap: 7px;
        padding: 6px 9px; border-radius: 999px;
        font-size: 0.69rem; font-weight: 800;
        border: 1px solid var(--smk-border);
        background: rgba(255,255,255,.025); color: #a9b5c5;
      }
      .smk-chip.good { border-color: rgba(52,211,153,.25); background: rgba(52,211,153,.08); color: #72e8b8; }
      .smk-chip.warn { border-color: rgba(251,191,36,.26); background: rgba(251,191,36,.08); color: #f8cf67; }
      .smk-chip.bad { border-color: rgba(251,113,133,.26); background: rgba(251,113,133,.08); color: #f89aaa; }

      .smk-section-label {
        margin-bottom: 2px;
        color: #f2f6fa;
        font-size: 0.92rem;
        font-weight: 800;
      }
      .smk-section-subtitle { color: #748398; font-size: 0.74rem; line-height: 1.45; }

      .smk-symbol-list { margin-top: 9px; }
      .smk-symbol-row {
        display: flex; align-items: center; justify-content: space-between;
        min-height: 42px; margin-bottom: 7px; padding: 8px 10px;
        border: 1px solid rgba(148,163,184,.11); border-radius: 12px;
        background: rgba(255,255,255,.018);
      }
      .smk-symbol-name { color: #eef4fa; font-size: .82rem; font-weight: 850; letter-spacing: .025em; }
      .smk-symbol-tag { color: #68798f; font-size: .65rem; text-transform: uppercase; letter-spacing: .08em; }
      .smk-symbol-dot { width: 7px; height: 7px; border-radius: 50%; background: #38bdf8; box-shadow: 0 0 8px rgba(56,189,248,.45); }

      .smk-status-card {
        border: 1px solid rgba(148,163,184,.11);
        border-radius: 13px;
        background: rgba(255,255,255,.018);
        padding: 11px;
        margin-top: 8px;
      }
      .smk-status-card-row { display:flex; justify-content:space-between; gap:12px; margin: 7px 0; font-size:.75rem; color:#718197; }
      .smk-status-card-row strong { color:#dbe4ee; text-align:right; }

      .pill {
        display: inline-flex; align-items: center;
        padding: 3px 8px; border-radius: 999px;
        border: 1px solid var(--smk-border);
        color: #a6b2c2; font-size: .72rem; font-weight: 750;
      }
      .pill.good { border-color: rgba(52,211,153,.25); background: rgba(52,211,153,.08); color:#74e6b9; }
      .pill.bad { border-color: rgba(251,113,133,.25); background: rgba(251,113,133,.08); color:#f699a9; }
      .hr { height: 1px; background: var(--smk-border); margin: 13px 0; }

      /* Streamlit cards, metrics, controls */
      [data-testid="stVerticalBlockBorderWrapper"] {
        border-color: var(--smk-border) !important;
        border-radius: 17px !important;
        background: var(--smk-panel) !important;
        box-shadow: 0 15px 38px rgba(0,0,0,0.12);
      }

      [data-testid="stMetric"] {
        min-height: 112px;
        padding: 15px 16px;
        border: 1px solid var(--smk-border);
        border-radius: 16px;
        background: var(--smk-panel-2);
        box-shadow: 0 13px 30px rgba(0,0,0,.13);
      }
      [data-testid="stMetricLabel"] { color: #7f8da0 !important; font-size: .74rem !important; }
      [data-testid="stMetricValue"] { color: #f4f8fb !important; font-size: 1.42rem !important; font-weight: 850 !important; }
      [data-testid="stMetricDelta"] { font-size: .72rem !important; }

      .stButton > button, .stDownloadButton > button, .stLinkButton > a {
        min-height: 39px;
        border-radius: 11px !important;
        border: 1px solid var(--smk-border-strong) !important;
        background: rgba(255,255,255,.035) !important;
        color: #dbe5ef !important;
        font-weight: 720 !important;
        transition: all 120ms ease;
      }
      .stButton > button:hover, .stDownloadButton > button:hover, .stLinkButton > a:hover {
        border-color: rgba(52,211,153,.35) !important;
        background: rgba(52,211,153,.08) !important;
        color: #7be8bc !important;
      }
      button[kind="primary"] {
        background: rgba(52,211,153,.14) !important;
        border-color: rgba(52,211,153,.34) !important;
        color: #75e8b9 !important;
      }

      [data-baseweb="select"] > div,
      [data-baseweb="input"] > div,
      [data-baseweb="textarea"] > div,
      [data-testid="stTextInputRootElement"],
      textarea {
        background: #07111c !important;
        border-color: var(--smk-border) !important;
        color: #dce5ef !important;
        border-radius: 11px !important;
      }

      [data-testid="stDataFrame"] {
        border: 1px solid var(--smk-border) !important;
        border-radius: 13px !important;
        overflow: hidden;
      }

      [data-baseweb="tab-list"] {
        gap: 5px;
        background: rgba(255,255,255,.018);
        padding: 5px;
        border-radius: 13px;
      }
      [data-baseweb="tab"] {
        border-radius: 9px;
        color: #8190a4;
      }
      [aria-selected="true"][data-baseweb="tab"] {
        background: rgba(52,211,153,.09);
        color: #78e8bb;
      }

      [data-testid="stAlert"] {
        border-radius: 13px !important;
        border: 1px solid var(--smk-border) !important;
        background: var(--smk-panel-2) !important;
      }

      [data-testid="stExpander"] {
        border: 1px solid var(--smk-border) !important;
        border-radius: 13px !important;
        background: var(--smk-panel) !important;
      }

      /* Hide default metric/card visual noise */
      .main-header { display: none !important; }

      @media (max-width: 900px) {
        .smk-topbar, .smk-page-header { align-items: flex-start; flex-direction: column; }
        .smk-status-stack { justify-content: flex-start; }
        .block-container { padding-left: .8rem !important; padding-right: .8rem !important; }
      }
    </style>
    """
    st.markdown(css, unsafe_allow_html=True)

# END PATCH

# --- Streamlit width compatibility helpers (self-contained) ---

# --- WIDTH SHIM (drop-in replacement) ---
def _install_width_shim():
    """
    Normalize Streamlit width API:
    - Prefer width="stretch" / "content"
    - Transparently convert legacy use_container_width to width
    - Only send use_container_width on fallback for very old Streamlit
    """
    import inspect

    _MISSING = object()

    def _wrap(func):
        if getattr(func, "_width_shim_applied", False):
            return func

        sig = None
        try:
            sig = inspect.signature(func)
        except Exception:
            pass

        def _inner(*args, **kwargs):
            # Pull both so we can normalize and avoid passing UCW on new API
            width = kwargs.pop("width", _MISSING)
            ucw   = kwargs.pop("use_container_width", _MISSING)

            # If caller used UCW, translate it to width unless width already set
            if width is _MISSING and ucw is not _MISSING:
                if bool(ucw):
                    width = "stretch"
                else:
                    width = "content"

            # Apply normalized width if we have one
            if width is not _MISSING:
                kwargs["width"] = width

            # Try modern call first (no UCW)
            try:
                return func(*args, **kwargs)
            except TypeError as e:
                # If function doesn't accept 'width' (old Streamlit), retry with UCW
                # Make a clean kwargs without 'width'
                kw2 = dict(kwargs)
                kw2.pop("width", None)

                # Decide UCW for fallback:
                # - If original UCW was provided, reuse it.
                # - Else if width=='stretch'/'content', convert to True/False.
                # - Else don't send UCW.
                send_ucw = _MISSING
                if ucw is not _MISSING:
                    send_ucw = bool(ucw)
                else:
                    w = kwargs.get("width", None)
                    if w == "stretch":
                        send_ucw = True
                    elif w == "content":
                        send_ucw = False

                if send_ucw is not _MISSING:
                    kw2["use_container_width"] = send_ucw

                try:
                    return func(*args, **kw2)
                except TypeError:
                    # Final fallback: call with neither width nor UCW
                    kw3 = dict(kw2)
                    kw3.pop("use_container_width", None)
                    return func(*args, **kw3)

        _inner._width_shim_applied = True
        _inner.__wrapped__ = func  # type: ignore
        return _inner

    # Functions we commonly use that have width/UCW semantics
    shim_targets = (
        "button",
        "form_submit_button",
        "link_button",
        "download_button",
        "dataframe",
        "data_editor",
        "line_chart",
        "area_chart",
        "bar_chart",
        "altair_chart",
        "plotly_chart",
        "pyplot",
        "image",
        # add more if you use them elsewhere
    )

    for name in shim_targets:
        func = getattr(st, name, None)
        if callable(func):
            setattr(st, name, _wrap(func))

_install_width_shim()

# Prefer calling with width="stretch" everywhere.
# Keep a lenient fallback for very old Streamlit that lacks 'width' support.
def _df(table, **kwargs):
    try:
        kwargs = {"width": "stretch", **kwargs}
        return st.dataframe(table, **kwargs)
    except TypeError:
        # Old Streamlit: try UCW; if even that fails, call bare
        try:
            k = dict(kwargs); k.pop("width", None)
            return st.dataframe(table, use_container_width=True, **k)
        except TypeError:
            k = dict(kwargs); k.pop("use_container_width", None)
            return st.dataframe(table, **k)

def _line(series, **kwargs):
    try:
        kwargs = {"width": "stretch", **kwargs}
        return st.line_chart(series, **kwargs)
    except TypeError:
        try:
            k = dict(kwargs); k.pop("width", None)
            return st.line_chart(series, use_container_width=True, **k)
        except TypeError:
            k = dict(kwargs); k.pop("use_container_width", None)
            return st.line_chart(series, **k)


def ui_link_button(label, url, *, primary=True, key=None, help=None):
    return st.link_button(
        label,
        url=url,
        type=("primary" if primary else "secondary"),
        key=key,
        help=help,
        width="stretch",
    )


def ui_download_button(label, data, file_name, mime, *, key=None, help=None):
    return st.download_button(
        label,
        data=data,
        file_name=file_name,
        mime=mime,
        key=key,
        help=help,
        width="stretch",
    )


def ui_dataframe(df, *, hide_index=False, height=None, key=None):
    return st.dataframe(df, hide_index=hide_index, height=height, key=key, width="stretch")


def ui_data_editor(df, *, num_rows="dynamic", hide_index=False, key=None):
    return st.data_editor(df, num_rows=num_rows, hide_index=hide_index, key=key, width="stretch")


def ui_button(label, *, key=None, help=None, disabled=False, on_click=None):
    return st.button(label, key=key, help=help, disabled=disabled, on_click=on_click, width="stretch")


def ui_line_chart(data, *, x=None, y=None, key=None):
    return st.line_chart(data, x=x, y=y, key=key, width="stretch")


def _get_alpaca_creds_from_redis(user_id: str, scope: str = "paper"):
    try:
        from common.utils.redis_cache import get_redis_client
    except Exception:
        return {}

    rc = None
    try:
        rc = get_redis_client()
    except Exception:
        pass

    import os
    paper_base_env = os.getenv("ALPACA_PAPER_BASE_URL", "https://paper-api.alpaca.markets")
    live_base_env  = os.getenv("ALPACA_LIVE_BASE_URL",  "https://api.alpaca.markets")

    if not rc:
        return {
            "base_url": (paper_base_env if scope == "paper" else live_base_env)
        }

    h = rc.hgetall(f"user:{user_id}:alpaca") or {}
    def _dec(x):
        return x.decode("utf-8", "ignore") if isinstance(x, (bytes, bytearray)) else x
    h = {str(_dec(k)): _dec(v) for k, v in h.items()}

    if scope == "paper":
        key   = h.get("paper_api_key")   or h.get("api_key_paper")   or h.get("API_KEY_PAPER")   or h.get("api_key")
        sec   = h.get("paper_secret_key")or h.get("secret_key_paper")or h.get("SECRET_KEY_PAPER")or h.get("secret_key")
        base  = h.get("paper_base_url")  or h.get("base_url_paper")  or h.get("PAPER_BASE_URL")  or h.get("base_url") \
                or paper_base_env
    else:
        key   = h.get("live_api_key")    or h.get("api_key_live")    or h.get("API_KEY_LIVE")    or h.get("api_key")
        sec   = h.get("live_secret_key") or h.get("secret_key_live") or h.get("SECRET_KEY_LIVE") or h.get("secret_key")
        base  = h.get("live_base_url")   or h.get("base_url_live")   or h.get("LIVE_BASE_URL")   or h.get("base_url") \
                or live_base_env

    out = {
        "api_key": (key or "").strip(),
        "secret_key": (sec or "").strip(),
        "base_url": (base or "").strip(),
    }
    return {k: v for k, v in out.items() if v}
    
# BEGIN PATCH: Admin email configuration
import os

def _parse_admin_emails() -> set:
    raw = (os.getenv("ADMIN_EMAILS") or "").strip()
    if not raw:
        return set()
    parts = [p.strip().lower() for p in raw.replace(";", ",").split(",")]
    return {p for p in parts if p}

ADMIN_EMAILS = _parse_admin_emails()
# END PATCH

def _load_watchlist_df(_uid=None):
    """
    Dashboard watchlist priority:
      1) If DAY_TRADE_MODE is ON and the worker wrote a rotating list to Redis
         (key: user:{uid}:daytrade_watchlist), show that.
      2) If "Use my custom watchlist" toggle is ON, show the saved custom list
         from redis_key("WATCHLIST", user_id=uid) or legacy user:{uid}:watchlist.
      3) Fallback to dashboard_data.get_watchlist().
    """
    import json
    import pandas as pd

    # local helpers
    def _b(v):
        if v is None: return ""
        if isinstance(v, (bytes, bytearray)):
            try: return v.decode().strip()
            except Exception: return str(v).strip()
        return str(v).strip()

    def _normalize_symbols(parts):
        out, seen = [], set()
        for p in parts or []:
            s = p.strip().upper().replace(" ", "").replace(".", "-")
            if not s: 
                continue
            if s not in seen:
                seen.add(s)
                out.append(s)
        return out

    # Resolve uid and Redis
    try:
        from common.config import config as _cfg
        import streamlit as st  # safe in app.py
        uid = _uid or getattr(_cfg, "USER_ID", None) or st.session_state.get("user_id") or "default"
    except Exception:
        try:
            import streamlit as st
            uid = _uid or st.session_state.get("user_id") or "default"
        except Exception:
            uid = _uid or "default"

    try:
        from common.utils.redis_cache import get_redis_client
        rc = get_redis_client()
    except Exception:
        rc = None

    # 1) DAY MODE rotating universe (what the worker trades this moment)
    try:
        day_mode = bool(getattr(_cfg, "DAY_TRADE_MODE", False))
    except Exception:
        day_mode = False

    if day_mode and rc:
        try:
            raw = rc.get(f"user:{uid}:daytrade_watchlist")
            if raw:
                lst = json.loads(_b(raw))
                if isinstance(lst, list) and lst:
                    return pd.DataFrame({"Symbol": _normalize_symbols(lst)})
        except Exception:
            pass

    # 2) Custom watchlist (when toggle is ON)
    if rc:
        try:
            tog = rc.hget(f"user:{uid}:settings", "use_custom_watchlist")
            use_custom = str(tog or "false").lower() in ("1", "true", "yes", "on")
        except Exception:
            use_custom = False

        if use_custom:
            # Try the normalized key first; fall back to legacy alias
            try:
                from common.utils.key_utils import redis_key
                wl_key = redis_key("WATCHLIST", user_id=uid)
            except Exception:
                # graceful fallback if redis_key helper is unavailable
                wl_key = f"user:{uid}:WATCHLIST"

            try:
                raw = rc.get(wl_key) or rc.get(f"user:{uid}:watchlist") or ""
                text_val = _b(raw)
                if text_val:
                    parts = [p for chunk in text_val.replace("\n", ",").split(",") for p in [chunk] if p]
                    syms = _normalize_symbols(parts)
                    if syms:
                        return pd.DataFrame({"Symbol": syms})
            except Exception:
                pass

    # 3) Fallback to your dashboard_data provider
    try:
        df = _dd_get_watchlist()
        if df is None:
            import pandas as pd
            df = pd.DataFrame(columns=["Symbol"])
        return df
    except Exception:
        import pandas as pd
        return pd.DataFrame(columns=["Symbol"])


def _load_open_positions_df(_uid=None):
    """Wrapper: dashboard_data.get_open_positions() takes no args."""
    return _dd_get_open_positions()


# Removed duplicate _load_trades_df definition during V2 cleanup.

# ---- Safe user id resolver (top-level helper) ----
def _resolve_user_id():
    import os
    try:
        # Prefer session; fall back to config or env var
        sid = st.session_state.get("user_id") or st.session_state.get("username")
    except Exception:
        sid = None
    if not sid:
        try:
            from common.config import config
            sid = getattr(config, "USER_ID", None)
        except Exception:
            sid = None
    return sid or "default"

# === Session State Initialization (FINAL PATCH) ===
# Keep user_id stable so it matches Stripe/Redis keys.
# Requires: `import uuid` and `from common.config import set_user_id` already imported.

if "user_id" not in st.session_state:
    # Prefer whatever your auth flow stores (adjust names if needed)
    candidate = (
        st.session_state.get("auth_email")
        or st.session_state.get("auth_username")
        or st.session_state.get("email")
        or st.session_state.get("username")
    )
    if candidate:
        st.session_state["user_id"] = str(candidate).strip().lower()
    else:
        # Last-resort fallback only (not ideal for billing)
        st.session_state["user_id"] = str(uuid.uuid4())

user_id = st.session_state["user_id"]
set_user_id(user_id)  # expose to the rest of the app

# Default flags
st.session_state.setdefault("logged_in", False)
st.session_state.setdefault("alpaca_configured", False)
st.session_state.setdefault("bot_running", False)
st.session_state.setdefault("bot_thread", None)

# === Helper Functions ===

# --- Add in app.py (top-level helpers) ---

# ========= Legal document loader =========
from pathlib import Path

def _legal_candidate_dirs():
    base = Path(__file__).resolve().parent
    custom = os.getenv("APP_LEGAL_DIR")
    dirs = []
    if custom:
        try:
            dirs.append(Path(custom).resolve())
        except Exception:
            pass
    # common defaults
    dirs += [
        base / "legal",
        base.parent / "legal",
        Path.cwd() / "legal",
        base,               # fallback to repo folder
        Path.cwd(),         # final fallback
    ]
    # de-dupe while preserving order
    seen, out = set(), []
    for d in dirs:
        if d not in seen:
            seen.add(d)
            out.append(d)
    return out

_LEGAL_FILES = {
    "terms":   "terms.md",
    "privacy": "privacy.md",
    "risk":    "risk.md",
    "refund":  "refund.md",
    "security":"security.md",
}

def load_legal_markdown(kind: str) -> tuple[str | None, str]:
    """
    Returns (content or None, where_found_string).
    where_found_string is for diagnostics; empty if not found.
    """
    fname = _LEGAL_FILES.get(kind)
    if not fname:
        return None, ""
    for d in _legal_candidate_dirs():
        try:
            p = (d / fname)
            if p.exists() and p.is_file():
                return p.read_text(encoding="utf-8"), str(p)
        except Exception:
            continue
    return None, ""

def legal_status_summary() -> dict:
    status = {}
    for k in ["terms", "privacy", "risk", "refund", "security"]:
        content, where = load_legal_markdown(k)
        status[k] = {"present": content is not None, "path": where}
    return status

# --- Auth helpers (password hashing, user storage, reset tokens) ---
import os, base64, json, secrets, time
from datetime import datetime, timedelta
from typing import Optional, Tuple

from common.utils.redis_cache import get_redis_client
from common.utils.key_utils import redis_key  # if you have it; otherwise not required

# Hashing (prefer bcrypt, fall back to sha256 if bcrypt absent)
try:
    import bcrypt
    def _hash_password(raw: str) -> str:
        salt = bcrypt.gensalt(rounds=12)
        return bcrypt.hashpw(raw.encode("utf-8"), salt).decode("utf-8")
    def _verify_password(raw: str, hashed: str) -> bool:
        try:
            return bcrypt.checkpw(raw.encode("utf-8"), hashed.encode("utf-8"))
        except Exception:
            return False
except Exception:
    import hashlib
    def _hash_password(raw: str) -> str:
        return hashlib.sha256(raw.encode("utf-8")).hexdigest()
    def _verify_password(raw: str, hashed: str) -> bool:
        return hashlib.sha256(raw.encode("utf-8")).hexdigest() == hashed

PASSWORD_MIN_LENGTH = int(os.getenv("PASSWORD_MIN_LENGTH", "10"))
RESET_TOKEN_TTL_SEC = int(os.getenv("RESET_TOKEN_TTL_SEC", "1800"))  # 30 min

# Redis keys
def _email_key(email: str) -> str:
    return f"email:{email.strip().lower()}"

def _user_email(uid: str) -> str:
    return f"user:{uid}:email"

def _user_hash(uid: str) -> str:
    return f"user:{uid}:password_hash"

def _reset_token_key(token: str) -> str:
    return f"passreset:{token}"

def _reset_cooldown_key(email: str) -> str:
    return f"passreset:cooldown:{email.strip().lower()}"

def _user_exists_by_email(rc, email: str) -> bool:
    try:
        return bool(rc.get(_email_key(email)))
    except Exception:
        return False

def _lookup_uid_by_email(rc, email: str) -> Optional[str]:
    try:
        uid = rc.get(_email_key(email))
        return uid if uid else None
    except Exception:
        return None

def _create_user(rc, uid: str, email: str, password: str) -> Tuple[bool, str]:
    if not email or "@" not in email:
        return False, "Invalid email."
    if len(password or "") < PASSWORD_MIN_LENGTH:
        return False, f"Password must be at least {PASSWORD_MIN_LENGTH} characters."
    if _user_exists_by_email(rc, email):
        return False, "An account with this email already exists."

    try:
        rc.set(_email_key(email), uid)
        rc.set(_user_email(uid), email)
        rc.set(_user_hash(uid), _hash_password(password))
        return True, "Created"
    except Exception as e:
        return False, f"Failed to create user: {e}"

def _check_password(rc, email: str, password: str) -> Tuple[bool, Optional[str]]:
    uid = _lookup_uid_by_email(rc, email)
    if not uid:
        return False, None
    try:
        stored = rc.get(_user_hash(uid))
        ok = _verify_password(password, stored or "")
        return ok, uid if ok else None
    except Exception:
        return False, None

def _issue_reset_token(rc, email: str) -> Optional[str]:
    # cooldown to avoid abuse
    try:
        if rc.get(_reset_cooldown_key(email)):
            return None
    except Exception:
        pass
    token = secrets.token_urlsafe(32)
    try:
        uid = _lookup_uid_by_email(rc, email)
        if not uid:
            return None
        rc.set(_reset_token_key(token), uid, ex=RESET_TOKEN_TTL_SEC)
        rc.set(_reset_cooldown_key(email), "1", ex=120)
        return token
    except Exception:
        return None

def _consume_reset_token(rc, token: str) -> Optional[str]:
    try:
        uid = rc.get(_reset_token_key(token))
        if uid:
            rc.delete(_reset_token_key(token))
            return uid
        return None
    except Exception:
        return None

def _set_user_password(rc, uid: str, new_password: str) -> bool:
    if len(new_password or "") < PASSWORD_MIN_LENGTH:
        return False
    try:
        rc.set(_user_hash(uid), _hash_password(new_password))
        return True
    except Exception:
        return False

def _send_password_reset_email(email: str, reset_url: str) -> bool:
    """
    Replace this with your transactional email provider.
    For development: print the URL on screen if env SEND_RESET_EMAIL != "1".
    """
    try:
        if os.getenv("SEND_RESET_EMAIL", "0") == "1":
            # Example: use your webhook or provider here.
            # from common.utils.email import send_html  # if you have a helper
            # send_html(to=email, subject="Reset your password", html=f"<p>Reset link: <a href='{reset_url}'>Reset Password</a></p>")
            return True
        else:
            # Dev mode: just surface in UI caller
            return False
    except Exception:
        return False

# --- Stable download helpers (avoid Streamlit media IDs) ---
import base64, hashlib
from datetime import datetime

def _download_csv_button(df, *, label="Download CSV", filename_prefix="export"):
    """
    Renders a stable download button for a DataFrame without using Streamlit's media store.
    The bytes live in the widget; no /media/<id>.csv links are created.
    """
    try:
        csv_bytes = df.to_csv(index=False).encode("utf-8")
    except Exception:
        # Fall back to a minimal CSV if df is not a DataFrame-like object
        csv_bytes = b""

    # Give each button a deterministic, unique key to avoid widget duplication
    digest = hashlib.md5(csv_bytes).hexdigest()[:8]
    filename = f"{filename_prefix}_{datetime.utcnow().strftime('%Y%m%d')}.csv"
    return st.download_button(
        label=label,
        data=csv_bytes,
        file_name=filename,
        mime="text/csv",
        key=f"dl_{filename_prefix}_{digest}"
    )

def _data_uri(bytes_blob: bytes, mime: str = "text/csv") -> str:
    """Optional: build a data: URL (useful if you must render an <a> link in markdown)."""
    b64 = base64.b64encode(bytes_blob).decode("ascii")
    return f"data:{mime};base64,{b64}"

# === Risk & Circuit Breakers (drop-in) =======================================
import os, time, json
from datetime import datetime, timedelta

try:
    from common.utils.redis_cache import get_redis_client as _get_rc
except Exception:
    _get_rc = lambda: None  # safe no-op if Redis isn't available

def _risk_cfg():
    """Thresholds are env-configurable; sane defaults provided."""
    return {
        "MAX_TRADES_PER_DAY": int(os.getenv("MAX_TRADES_PER_DAY", "25")),
        "ERROR_BURST_MAX": int(os.getenv("ERROR_BURST_MAX", "5")),
        "ERROR_BURST_WINDOW": int(os.getenv("ERROR_BURST_WINDOW", "60")),  # seconds
        "MIN_BUYING_POWER": float(os.getenv("MIN_BUYING_POWER", "10.0")),  # USD
    }

def _risk_reset_if_new_day(uid: str):
    """Resets daily counters and clears halt each UTC day."""
    rc = _get_rc()
    if not rc:
        return
    k = f"user:{uid}:risk:last_reset_date"
    last = (rc.get(k) or "").split("T")[0]
    today = datetime.utcnow().date().isoformat()
    if last != today:
        pipe = rc.pipeline()
        pipe.set(k, datetime.utcnow().isoformat())
        pipe.set(f"user:{uid}:risk:trades_today", "0")
        pipe.set(f"user:{uid}:breaker:halted", "false")
        pipe.delete(f"user:{uid}:breaker:error_burst")
        pipe.execute()

def _trades_today(uid: str) -> int:
    rc = _get_rc()
    if not rc:
        return 0
    try:
        return int(rc.get(f"user:{uid}:risk:trades_today") or 0)
    except Exception:
        return 0

def _inc_trades_today(uid: str, n: int = 1) -> int:
    rc = _get_rc()
    if not rc:
        return 0
    k = f"user:{uid}:risk:trades_today"
    try:
        return int(rc.incrby(k, n))
    except Exception:
        v = int(rc.get(k) or 0) + n
        rc.set(k, str(v))
        return v

def _error_burst(uid: str, inc: bool = False) -> int:
    """
    Returns current error burst count; if inc=True, increments and (re)sets TTL.
    """
    rc = _get_rc()
    if not rc:
        return 0
    k = f"user:{uid}:breaker:error_burst"
    if inc:
        win = _risk_cfg()["ERROR_BURST_WINDOW"]
        pipe = rc.pipeline()
        pipe.incr(k, 1)
        pipe.expire(k, win)
        v, _ = pipe.execute()
        return int(v or 0)
    else:
        return int(rc.get(k) or 0)

def _is_halted(uid: str) -> bool:
    rc = _get_rc()
    if not rc:
        return False
    val = str(rc.get(f"user:{uid}:breaker:halted") or "false").lower()
    return val in ("1", "true", "yes", "on")

def _halt(uid: str, reason: str, ttl: int = 3600):
    rc = _get_rc()
    if not rc:
        return
    rc.set(f"user:{uid}:breaker:halted", "true", ex=ttl)
    rc.set(f"user:{uid}:breaker:last_reason", reason, ex=ttl)

def _last_halt_reason(uid: str) -> str:
    rc = _get_rc()
    if not rc:
        return ""
    return (rc.get(f"user:{uid}:breaker:last_reason") or "").decode() if hasattr(rc.get("x"), "decode") else (rc.get(f"user:{uid}:breaker:last_reason") or "")
# ============================================================================ 

def render_password_reset_view(token: str):
    import streamlit as st
    rc = get_redis_client()
    uid = _consume_reset_token(rc, token)
    if not uid:
        st.error("This reset link is invalid or expired.")
        return

    st.markdown('<div class="main-header"><span>Reset Password</span></div>', unsafe_allow_html=True)
    with st.form("reset_form"):
        new_pw = st.text_input("New Password", type="password")
        confirm = st.text_input("Confirm New Password", type="password")
        submit = st.form_submit_button("Update Password", width="stretch")

    if submit:
        if new_pw != confirm:
            st.error("Passwords do not match.")
        elif len(new_pw or "") < PASSWORD_MIN_LENGTH:
            st.error(f"Password must be at least {PASSWORD_MIN_LENGTH} characters.")
        else:
            ok = _set_user_password(rc, uid, new_pw)
            if not ok:
                st.error("Failed to set new password.")
            else:
                st.success("Your password has been updated. You can now sign in.")
                st.session_state["logged_in"] = True
                st.session_state["user_id"] = uid
                st.rerun()

# --- Legal docs loader for auth page ---
from pathlib import Path

def _load_md(path: str) -> str:
    p = Path(path)
    try:
        if p.exists():
            return p.read_text(encoding="utf-8")
    except Exception:
        pass
    return "(document unavailable)"

def render_legal_snippet_on_auth():
    import streamlit as st
    with st.expander("Terms of Service"):
        st.markdown(_load_md("legal/terms.md"))
    with st.expander("Privacy Policy"):
        st.markdown(_load_md("legal/privacy.md"))


# --- Put this in app.py (top-level helpers) OR in common/ensemble_model.py ---
def predict_blended_proba(ticker: str, snapshot=None) -> float:
    """
    Safe wrapper so worker/UI can call a stable name.
    """
    try:
        from common.ensemble_model import EnsembleModel
        em = EnsembleModel()
        return float(em.predict_blended_proba(ticker, snapshot=snapshot))
    except Exception:
        # Fallback to weighted_proba if available
        try:
            from common.ensemble_model import weighted_proba
            p = weighted_proba(ticker, snapshot=snapshot)
            return float(p if p is not None else 0.0)
        except Exception:
            return 0.0

# --- Place near other UI loaders in app.py ---
# Removed duplicate _load_trades_df definition during V2 cleanup.

# ================= Alpaca bootstrap (single source of truth = Redis) =================

# Removed duplicate _alpaca_healthcheck definition during V2 cleanup.

def _read_mode_from_redis(user_id: str):
    """Returns (is_paper: bool, label: str). Defaults to Paper Trading."""
    is_paper = True
    label = "Paper Trading"
    try:
        import json
        from common.utils.redis_cache import get_redis_client
        rc = get_redis_client()
        if rc:
            raw = rc.get(f"user:{user_id}:mode")
            if raw:
                obj = json.loads(raw)
                is_paper = bool(obj.get("paper", True))
                label = str(obj.get("display") or ("Paper Trading" if is_paper else "Live Trading"))
            else:
                # legacy: settings.h["trading_mode"]
                tm = rc.hget(f"user:{user_id}:settings", "trading_mode") or "Paper Trading"
                is_paper = "paper" in str(tm).lower()
                label = "Paper Trading" if is_paper else "Live Trading"
    except Exception:
        pass
    return is_paper, label

def _apply_alpaca_config_from_hash(h: dict, is_paper: bool) -> None:
    """Put keys from Redis into config.* so api_manager can reinit."""
    try:
        from common.config import config as _cfg
        import os
        if is_paper:
            _cfg.PAPER_TRADING_MODE = True
            _cfg.ALPACA_PAPER_API_KEY   = h.get("paper_api_key")   or h.get("api_key_paper")   or _cfg.__dict__.get("ALPACA_PAPER_API_KEY")
            _cfg.ALPACA_PAPER_SECRET_KEY= h.get("paper_secret_key")or h.get("secret_key_paper")or _cfg.__dict__.get("ALPACA_PAPER_SECRET_KEY")
            _cfg.ALPACA_PAPER_BASE_URL  = h.get("paper_base_url")  or _cfg.__dict__.get("ALPACA_PAPER_BASE_URL", "https://paper-api.alpaca.markets")
        else:
            _cfg.PAPER_TRADING_MODE = False
            _cfg.ALPACA_LIVE_API_KEY   = h.get("live_api_key")    or h.get("api_key_live")    or _cfg.__dict__.get("ALPACA_LIVE_API_KEY")
            _cfg.ALPACA_LIVE_SECRET_KEY= h.get("live_secret_key") or h.get("secret_key_live") or _cfg.__dict__.get("ALPACA_LIVE_SECRET_KEY")
            _cfg.ALPACA_LIVE_BASE_URL  = h.get("live_base_url")   or _cfg.__dict__.get("ALPACA_LIVE_BASE_URL", "https://api.alpaca.markets")

        if not getattr(_cfg, "ALPACA_FEED", None):
            _cfg.ALPACA_FEED = os.getenv("ALPACA_FEED", "iex")
    except Exception:
        pass

def initialize_alpaca_from_redis(user_id: str) -> bool:
    """
    Single-source initializer: reads user:{uid}:alpaca + user:{uid}:mode from Redis,
    updates config, reinitializes api_manager, stores session client, and health-checks.
    """
    try:
        from common.utils.redis_cache import get_redis_client
        from common import api_manager
        import streamlit as st
        rc = get_redis_client()
    except Exception:
        rc = None

    if rc is None:
        return False

    try:
        h = rc.hgetall(f"user:{user_id}:alpaca") or {}
        is_paper, label = _read_mode_from_redis(user_id)
        _apply_alpaca_config_from_hash(h, is_paper)

        # Try to (re)initialize the shared client
        api = None
        try:
            # Preferred in your codebase
            api = api_manager.reinitialize_api()
        except Exception:
            # Fallbacks if your api_manager uses different names
            try:
                api_manager.init_api_from_config()
                api = getattr(api_manager, "api", None)
            except Exception:
                api = getattr(api_manager, "api", None)

        if api and _alpaca_healthcheck(api):
            try:
                st.session_state["alpaca_api"] = api
            except Exception:
                pass
            try:
                from common.logger import logger
                logger.info(f"Alpaca connected ({'PAPER' if is_paper else 'LIVE'}) via Admin creds")
            except Exception:
                pass
            return True
    except Exception:
        pass
    return False

def ensure_alpaca_client(user_id: str) -> bool:
    """Used by pages: check current client; if not healthy, initialize from Admin creds."""
    try:
        from common import api_manager
        import streamlit as st
        api = st.session_state.get("alpaca_api") or getattr(api_manager, "api", None)
    except Exception:
        api = None

    if _alpaca_healthcheck(api):
        return True
    return initialize_alpaca_from_redis(user_id)

# --- Persistent session helpers (cookie + Redis) ---
import os, secrets

try:
    from streamlit_cookies_manager import EncryptedCookieManager
except Exception:
    EncryptedCookieManager = None

# --- Persistent session helpers (cookie + Redis) ---
DISABLE_COOKIES = os.getenv("DISABLE_COOKIES", "").lower() in ("1", "true", "yes")

def _init_cookie_manager():
    if EncryptedCookieManager is None or DISABLE_COOKIES:
        return None
    return EncryptedCookieManager(
        prefix="smkgpt_",
        password=os.getenv("COOKIE_SECRET", "dev-not-secret"),
    )

def cookies():
    cm = st.session_state.get("_cm")
    if cm is None:
        cm = _init_cookie_manager()
        st.session_state["_cm"] = cm
    if cm is None:
        return None

    if not st.session_state.get("_cookies_ready", False):
        try:
            ready = cm.ready()
        except Exception:
            ready = False
        if ready:
            st.session_state["_cookies_ready"] = True
        else:
            attempts = st.session_state.get("_cookies_init_attempts", 0)
            if attempts < 1:
                st.session_state["_cookies_init_attempts"] = attempts + 1
                st.info("Initializing secure session…")
                st.stop()

    if st.session_state.get("_cookies_ready", False):
        pending = st.session_state.pop("_pending_cookie_session", None)
        if pending:
            try:
                cm.set("session", pending["tok"], max_age=pending["ttl"])
                cm.save()
            except Exception:
                pass
    return cm

def _cookies():  # back-compat alias
    return cookies()

# BEGIN PATCH: Fix cookie session restore + optional sliding TTL
def restore_session_from_cookie() -> bool:
    try:
        rc = get_redis_client()
    except Exception:
        rc = None

    cm = cookies()
    if cm is None or not st.session_state.get("_cookies_ready", False):
        return False

    tok = cm.get("session")
    if not tok:
        return False

    uid = None
    try:
        uid = rc.get(f"session:{tok}") if rc else None
    except Exception:
        uid = None

    if not uid:
        return False

    # Normalize bytes -> str
    try:
        if isinstance(uid, (bytes, bytearray)):
            uid = uid.decode("utf-8")
    except Exception:
        pass

    st.session_state["logged_in"] = True
    st.session_state["user_id"] = uid

    # Keep common.config.USER_ID in sync (best-effort)
    try:
        from common.config import set_user_id as _set_user_id
        _set_user_id(uid)
    except Exception:
        pass

    # Optional: sliding session expiry (refresh TTL on activity)
    # Default: ON. Set SLIDING_SESSION_TTL=0 to disable.
    try:
        sliding = os.getenv("SLIDING_SESSION_TTL", "1").lower() in ("1", "true", "yes", "on")
        if sliding and rc:
            ttl_hours = int(os.getenv("SESSION_TTL_HOURS", "2"))
            ttl = max(1, ttl_hours) * 3600
            try:
                rc.expire(f"session:{tok}", ttl)
            except Exception:
                pass
            try:
                cm.set("session", tok, max_age=ttl)
                cm.save()
            except Exception:
                pass
    except Exception:
        pass

    return True
# END PATCH

def create_persistent_session(user_id: str, ttl_hours: int = None):
    try:
        rc = get_redis_client()
    except Exception:
        rc = None
    ttl_hours = ttl_hours or int(os.getenv("SESSION_TTL_HOURS", "2"))
    ttl = max(1, int(ttl_hours)) * 3600
    tok = secrets.token_urlsafe(32)
    if rc:
        try: rc.set(f"session:{tok}", user_id, ex=ttl)
        except Exception: pass

    cm = cookies()
    ready = st.session_state.get("_cookies_ready", False)
    if cm is not None and ready:
        try:
            cm.set("session", tok, max_age=ttl)
            cm.save()
        except Exception:
            st.session_state["_pending_cookie_session"] = {"tok": tok, "ttl": ttl}
    else:
        st.session_state["_pending_cookie_session"] = {"tok": tok, "ttl": ttl}

    st.session_state["logged_in"] = True
    st.session_state["user_id"] = user_id
    try:
        from common.config import set_user_id as _set_user_id
        _set_user_id(user_id)
    except Exception:
        pass

def logout_everywhere():
    try:
        rc = get_redis_client()
    except Exception:
        rc = None
    cm = cookies()
    ready = st.session_state.get("_cookies_ready", False)
    tok = cm.get("session") if (cm is not None and ready) else None
    if tok and rc:
        try: rc.delete(f"session:{tok}")
        except Exception: pass
    if cm is not None and ready:
        try:
            cm.delete("session")
            cm.save()
        except Exception:
            pass
    for k in ("logged_in", "user_id", "alpaca_api", "nav_page",
              "alpaca_configured", "nav_override"):
        st.session_state.pop(k, None)

# --- Alpaca connectivity + Watchlist helpers ---

# --- UI-side Alpaca resolver & connector (uses the same keys the worker expects) ---
def _resolve_alpaca_creds_for_app(user_id: str):
    """Return (key, secret, base, scope_label, source_label)."""
    from common.utils.redis_cache import get_redis_client
    rc = get_redis_client()

    def _pick(d: dict, names: list[str], default: str = "") -> str:
        for n in names:
            v = d.get(n)
            if v:
                return v
        return default

    def _hgetall(k: str) -> dict:
        try:
            return rc.hgetall(k) or {}
        except Exception:
            return {}

    def _get(k: str) -> str:
        try:
            return rc.get(k) or ""
        except Exception:
            return ""

    # Determine scope (defaults to paper)
    import json
    scope_json = {}
    try:
        scope_raw = _get(f"user:{user_id}:mode") or "{}"
        scope_json = json.loads(scope_raw)
    except Exception:
        scope_json = {}
    scope_is_paper = bool(scope_json.get("paper", True))
    scope_label = "paper" if scope_is_paper else "live"

    # Aliases
    PAPER_KEY  = ["paper_api_key", "ALPACA_PAPER_API_KEY", "paper_key_id", "paper_key", "alpaca_paper_api_key", "alpaca_paper_key_id"]
    PAPER_SEC  = ["paper_secret_key", "ALPACA_PAPER_SECRET_KEY", "paper_secret", "alpaca_paper_secret_key"]
    PAPER_BASE = ["paper_base_url", "ALPACA_PAPER_BASE_URL", "base_url_paper"]
    LIVE_KEY   = ["live_api_key", "ALPACA_LIVE_API_KEY", "live_key_id", "live_key", "alpaca_live_api_key", "alpaca_live_key_id"]
    LIVE_SEC   = ["live_secret_key", "ALPACA_LIVE_SECRET_KEY", "live_secret", "alpaca_live_secret_key"]
    LIVE_BASE  = ["live_base_url", "ALPACA_LIVE_BASE_URL", "base_url_live"]
    GEN_KEY    = ["ALPACA_API_KEY", "api_key", "key_id"]
    GEN_SEC    = ["ALPACA_SECRET_KEY", "api_secret", "secret_key"]
    GEN_BASE   = ["ALPACA_BASE_URL", "base_url"]

    # 1) user:{uid}:alpaca hash
    h = _hgetall(f"user:{user_id}:alpaca") or _hgetall(f"user:{user_id.lower()}:alpaca") or _hgetall(f"user:{user_id.upper()}:alpaca")
    if h:
        if scope_is_paper:
            key  = _pick(h, PAPER_KEY + GEN_KEY)
            sec  = _pick(h, PAPER_SEC + GEN_SEC)
            base = _pick(h, PAPER_BASE + GEN_BASE, "https://paper-api.alpaca.markets")
        else:
            key  = _pick(h, LIVE_KEY + GEN_KEY)
            sec  = _pick(h, LIVE_SEC + GEN_SEC)
            base = _pick(h, LIVE_BASE + GEN_BASE, "https://api.alpaca.markets")
        if key and sec:
            return key, sec, base, scope_label, "user:{uid}:alpaca"

    # 2) user:{uid}:settings hash
    s = _hgetall(f"user:{user_id}:settings")
    if s:
        if scope_is_paper:
            key  = _pick(s, ["ALPACA_PAPER_API_KEY"] + GEN_KEY)
            sec  = _pick(s, ["ALPACA_PAPER_SECRET_KEY"] + GEN_SEC)
            base = _pick(s, ["ALPACA_PAPER_BASE_URL"] + GEN_BASE, "https://paper-api.alpaca.markets")
        else:
            key  = _pick(s, ["ALPACA_LIVE_API_KEY"] + GEN_KEY)
            sec  = _pick(s, ["ALPACA_LIVE_SECRET_KEY"] + GEN_SEC)
            base = _pick(s, ["ALPACA_LIVE_BASE_URL"] + GEN_BASE, "https://api.alpaca.markets")
        if key and sec:
            return key, sec, base, scope_label, "user:{uid}:settings"

    # 3) string keys (legacy)
    if scope_is_paper:
        key  = _get(f"user:{user_id}:ALPACA_PAPER_API_KEY") or _get(f"user:{user_id}:ALPACA_API_KEY")
        sec  = _get(f"user:{user_id}:ALPACA_PAPER_SECRET_KEY") or _get(f"user:{user_id}:ALPACA_SECRET_KEY")
        base = _get(f"user:{user_id}:ALPACA_PAPER_BASE_URL") or _get(f"user:{user_id}:ALPACA_BASE_URL") or "https://paper-api.alpaca.markets"
    else:
        key  = _get(f"user:{user_id}:ALPACA_LIVE_API_KEY") or _get(f"user:{user_id}:ALPACA_API_KEY")
        sec  = _get(f"user:{user_id}:ALPACA_LIVE_SECRET_KEY") or _get(f"user:{user_id}:ALPACA_SECRET_KEY")
        base = _get(f"user:{user_id}:ALPACA_LIVE_BASE_URL") or _get(f"user:{user_id}:ALPACA_BASE_URL") or "https://api.alpaca.markets"
    if key and sec:
        return key, sec, base, scope_label, "user:{uid}:ALPACA_*"

    return "", "", "https://paper-api.alpaca.markets" if scope_is_paper else "https://api.alpaca.markets", scope_label, "(none)"

def ensure_app_alpaca_client(user_id: str) -> bool:
    """
    Initialize api_manager.api for the Streamlit app process so Market Watch can fetch bars.
    Mirrors worker logic; safe no-op if already connected.
    """
    from common import api_manager
    from common.config import config as _cfg

    # If already connected and account ping works, keep it.
    if getattr(api_manager, "api", None) is not None:
        try:
            _ = api_manager.api.get_account()
            return True
        except Exception:
            pass  # fall through to reinit

    key, sec, base, scope_label, source = _resolve_alpaca_creds_for_app(user_id)
    _cfg.PAPER_TRADING_MODE = (scope_label == "paper")
    _cfg.ALPACA_API_KEY    = key or ""
    _cfg.ALPACA_SECRET_KEY = sec or ""
    _cfg.ALPACA_BASE_URL   = base or ""
    setattr(_cfg, "ALPACA_FEED", getattr(_cfg, "ALPACA_FEED", "iex"))

    # Connect
    api_manager.api = None
    client = api_manager.initialize_api(force=True)
    if client:
        try:
            api_manager.enable_alpaca_feed_fallback()
        except Exception:
            pass
        # also expose in session_state for other code paths that expect it
        try:
            st.session_state["alpaca_api"] = client
        except Exception:
            pass
        return True
    return False

# --- Cached batched fetch for daily bars (reduces retries/rate limits) ---
@st.cache_data(ttl=60)
def _fetch_daily_bars_cached(symbols: tuple, limit: int, feed: str):
    import pandas as pd
    from common import api_manager

    api = st.session_state.get("alpaca_api") or api_manager.api
    if api is None:
        return None

    frames = []
    # Batch in chunks to avoid heavy multi-symbol queries
    chunk_size = 20
    for i in range(0, len(symbols), chunk_size):
        chunk = list(symbols[i:i + chunk_size])
        try:
            resp = api.get_bars(chunk, "1Day", limit=limit, feed=feed)
            df = getattr(resp, "df", None)
            if df is None:
                try:
                    df = pd.DataFrame(resp)
                except Exception:
                    df = None
            if df is not None and not df.empty:
                if isinstance(df.index, pd.MultiIndex):
                    df = df.reset_index()
                frames.append(df)
        except Exception:
            # swallow chunk errors; next chunk might succeed
            continue
        # tiny sleep between chunks to be nice to the API
        time.sleep(0.15)

    if not frames:
        return None
    return pd.concat(frames, ignore_index=True)

def is_alpaca_connected() -> bool:
    """
    Source of truth for UI: try to ensure a client exists and can fetch account.
    Also updates st.session_state['alpaca_configured'].
    """
    try:
        client = api_manager.get_api() or api_manager.initialize_api()
        acct = api_manager.safe_api_call(client.get_account) if client else None
        ok = bool(acct)
        st.session_state["alpaca_configured"] = ok
        return ok
    except Exception:
        st.session_state["alpaca_configured"] = False
        return False


def _parse_watchlist_value(val):
    # Accept list, JSON, or comma-separated string
    if val is None:
        return []
    if isinstance(val, list):
        return [str(x).strip().upper() for x in val if str(x).strip()]
    if isinstance(val, (bytes, bytearray)):
        val = val.decode("utf-8", errors="ignore")
    if isinstance(val, str):
        s = val.strip()
        if not s:
            return []
        if s.startswith("[") and s.endswith("]"):
            try:
                parsed = json.loads(s)
                if isinstance(parsed, list):
                    return [str(x).strip().upper() for x in parsed if str(x).strip()]
            except Exception:
                pass
        return [t.strip().upper() for t in s.split(",") if t.strip()]
    return []


def get_current_universe() -> list[str]:
    """
    Unified, toggle-aware watchlist loader.
    If 'use_custom_watchlist' is OFF, returns config/default list even if a custom list exists.
    If ON, returns the Redis-stored custom list from the canonical key.
    """
    try:
        rc = get_redis_client()
    except Exception:
        rc = None

    uid = getattr(config, "USER_ID", "default")

    # Respect toggle if available
    use_custom = True
    if rc:
        try:
            flag = rc.hget(f"user:{uid}:settings", "use_custom_watchlist")
            use_custom = str(flag or "false").lower() in ("1", "true", "yes", "on")
        except Exception:
            use_custom = True  # if settings unreachable, default to using custom if present

    # If toggle ON, load canonical watchlist from Redis
    if use_custom and rc:
        try:
            v = rc.get(redis_key("WATCHLIST", user_id=uid))
            wl = _parse_watchlist_value(v)
            if wl:
                # Dedup while preserving order
                seen = set()
                out = []
                for t in wl:
                    if t not in seen:
                        out.append(t)
                        seen.add(t)
                return out
        except Exception:
            pass

    # If toggle OFF or no Redis list, fall back to config
    for attr in ("WATCHLIST", "TICKERS"):
        v = getattr(config, attr, None)
        wl = _parse_watchlist_value(v)
        if wl:
            return wl

    # Fallback default
    return ["AAPL", "MSFT", "NVDA", "TSLA", "AMZN", "META", "GOOGL", "AMD", "NFLX", "INTC"]

def persist_watchlist(tickers: list[str]) -> None:
    """
    Save watchlist (comma-separated) to the canonical key used by worker/UI.
    """
    try:
        rc = get_redis_client()
    except Exception:
        rc = None
    if not rc:
        return
    uid = getattr(config, "USER_ID", "default")
    k = redis_key("WATCHLIST", user_id=uid)
    try:
        csv_val = ",".join([str(t).strip().upper() for t in tickers if str(t).strip()])
        rc.set(k, csv_val)
    except Exception:
        pass

    # Clear any pending session cookie that hasn't been flushed yet
    st.session_state.pop("_pending_cookie_session", None)

    st.session_state.clear()
    st.rerun()

# --- Access control helpers ---

try:
    rc = get_redis_client()
except Exception:
    rc = None

# ==== Access control helpers ====
PUBLIC_PAGES = {"Subscription", "Admin"}  # pages allowed without subscription/email

def _get_user_email_rc(uid: str) -> str | None:
    try:
        from common.utils.redis_cache import get_redis_client
        rc = get_redis_client()
        return rc.get(f"user:{uid}:email") if rc else None
    except Exception:
        return None

def get_user_email(user_id: str) -> str | None:
    if not rc:
        return None
    try:
        v = rc.get(f"user:{user_id}:email")
        if v is None:
            # Fallback: some builds stored email in profile hash
            try:
                v = rc.hget(f"user:{user_id}:profile", "email")
            except Exception:
                v = None

        if v is None:
            return None

        if isinstance(v, (bytes, bytearray)):
            v = v.decode("utf-8", errors="ignore")

        s = str(v).strip().lower()
        return s or None
    except Exception:
        return None

def set_user_email(user_id: str, email: str) -> bool:
    if not rc:
        return False
    try:
        pipe = rc.pipeline()
        pipe.set(f"user:{user_id}:email", email.strip().lower())
        pipe.hset(f"user:{user_id}:profile", mapping={"email": email.strip().lower()})
        pipe.sadd("users:all", user_id)  # keeps a simple list of known users
        pipe.execute()
        return True
    except Exception:
        return False

# --- Subscription helpers (centralized) ---

# central helper
def user_has_active_subscription(user_id: str) -> bool:
    # Private/local mode must be explicitly enabled. Hosted deployments remain
    # subscription-gated and fail closed by default.
    if not bool(getattr(config, "REQUIRE_ACTIVE_SUBSCRIPTION", True)):
        return True
    try:
        from common.subscription_manager import subscription_manager
        return bool(subscription_manager.check_user_subscription(user_id))
    except Exception:
        return False  # default to INACTIVE on any error

def can_access_page(user_id: str, page_name: str) -> bool:
    """Return True if the user can access page_name."""
    if page_name in PUBLIC_PAGES:
        return True
    return user_has_active_subscription(user_id)

def guard_page(user_id: str, page_name: str) -> bool:
    """
    If access is denied, render a friendly message and return False.
    Call this right before rendering the page.
    """
    if can_access_page(user_id, page_name):
        return True
    st.error("Subscription required")
    st.info("You can access **Subscription** and **Admin** pages without a subscription.")
    st.link_button("Go to Subscription", "#", type="primary")  # replace "#" with routing if you add it
    return False

def require_subscription_central(user_id: str) -> bool:
    """
    Return True if user is allowed to access protected pages.
    Renders a friendly message otherwise.
    """
    ok = user_has_active_subscription(user_id)
    if not ok:
        st.error("Subscription required")
        st.info("Visit the **Subscription** page to activate your account.")
    return ok

def _build_stripe_payment_link(user_id: str, email: str | None = None) -> str:
    from urllib.parse import urlencode
    base = os.getenv("STRIPE_PAYMENT_LINK", "https://buy.stripe.com/dRmaEXctG63ib7P7vw3AY00")
    params = {"client_reference_id": user_id}
    if email:
        # change to 'locked_prefilled_email' if you want the email read-only
        params["prefilled_email"] = email
    sep = "&" if "?" in base else "?"
    return f"{base}{sep}{urlencode(params)}"

def _get_rc_for_app():
    try:
        url = os.getenv("REDIS_URL", "redis://localhost:6379")
        return redis.from_url(url, decode_responses=True)
    except Exception:
        return None

def _show_alpaca_missing_banner(user_id: str):
    st.error("Alpaca not configured")
    st.markdown(
        "To enable trading and live metrics, add your Alpaca API key & secret on **Account → Alpaca API Credentials**."
    )
    cols = st.columns([1, 3])
    with cols[0]:
        if st.button("Connect Alpaca"):
            st.session_state["nav_override"] = "Account"
            st.rerun()
    with cols[1]:
        # Optional: show currently detected feed
        try:
            from common.config import config as _cfg
            st.caption(f"Current market data feed: **{getattr(_cfg, 'ALPACA_FEED', 'iex')}**")
        except Exception:
            pass

def _get_user_trading_scope(rc, user_id: str) -> str:
    """
    Returns 'paper' or 'live' based on user:{id}:mode JSON blob or falls back to settings.
    """
    try:
        raw = rc.get(f"user:{user_id}:mode")
        if raw:
            obj = json.loads(raw)
            return "paper" if obj.get("paper", True) else "live"
    except Exception:
        pass
    # Fallback to a sane default
    return "paper"

def build_user_alpaca_client(user_id: str) -> REST | None:
    """
    Build a per-user Alpaca REST client from creds in Redis: user:{id}:alpaca
    Chooses paper vs live based on user:{id}:mode.
    """
    rc = _get_rc_for_app()
    if not rc:
        return None
    try:
        creds = rc.hgetall(f"user:{user_id}:alpaca") or {}
        scope = _get_user_trading_scope(rc, user_id)
        if scope == "paper":
            key = (creds.get("api_key_paper") or "").strip()
            sec = (creds.get("secret_key_paper") or "").strip()
            base = "https://paper-api.alpaca.markets"
        else:
            key = (creds.get("api_key_live") or "").strip()
            sec = (creds.get("secret_key_live") or "").strip()
            base = "https://api.alpaca.markets"

        if not key or not sec:
            return None

        client = REST(key_id=key, secret_key=sec, base_url=base, api_version="v2")
        # Light sanity
        _ = client.get_account()
        return client
    except Exception:
        return None

def fetch_live_account_equity(user_id: str) -> float | None:
    """
    Return current Alpaca account equity (float) or None if unavailable.
    """
    client = build_user_alpaca_client(user_id)
    if not client:
        return None
    try:
        acct = client.get_account()
        return float(acct.equity)
    except Exception:
        return None

def generate_unique_key(prefix, user_id=None):
    """Generate unique keys for Streamlit components"""
    if user_id:
        return f"{prefix}_{user_id}_{uuid.uuid4().hex[:8]}"
    return f"{prefix}_{uuid.uuid4().hex[:8]}"

def render_account_summary(user_id: str):
    """
    Shows Alpaca account metrics if the user's API is connected.
    Safe to call on the dashboard.
    """
    from common import api_manager

    st.subheader("Account Summary")

    api = getattr(api_manager, "api", None)
    if not api:
        st.info("Connect your Alpaca API keys to see account metrics.")
        return

    try:
        acct = api.get_account()
        equity = float(acct.equity or 0)
        cash = float(acct.cash or 0)
        buying_power = float(acct.buying_power or 0)
        portfolio_value = float(getattr(acct, "portfolio_value", equity) or 0)

        c1, c2, c3, c4 = st.columns(4)
        with c1:
            st.metric("Account Equity", f"${equity:,.2f}")
        with c2:
            st.metric("Cash", f"${cash:,.2f}")
        with c3:
            st.metric("Buying Power", f"${buying_power:,.2f}")
        with c4:
            st.metric("Portfolio Value", f"${portfolio_value:,.2f}")
    except Exception as e:
        st.warning(f"Could not load account metrics: {e}")

def _debug_redis_client(rc) -> None:
    """Write a tiny test key and show precise errors in the UI."""
    try:
        rc.ping()
    except Exception as e:
        st.error(f"Redis ping failed: {e}")
        return
    # Try a write with TTL so we don’t litter
    try:
        rc.set("health:test_write", "1", ex=15)
        st.info("Redis write test succeeded (key: health:test_write, TTL 15s).")
    except Exception as e:
        st.error(f"Redis write test failed: {e}")

def _persist_trading_mode_debug(user_id: str, is_paper: bool, display: str) -> bool:
    """
    Persist the selected trading mode in both places:
      1) Hash:   user:{id}:settings -> trading_mode = display
      2) String: user:{id}:mode     -> {"paper": <bool>, "updated_at": <iso UTC>}
    Returns True on success, False on any failure (non-fatal).
    """
    try:
        # Prefer a fresh client (avoids stale connection issues)
        rc = get_redis_client() or globals().get("redis_client")
        if not rc:
            st.warning("No Redis client available to persist trading mode.")
            return False

        # Optional diagnostics while you’re debugging
        _debug_redis_client(rc)

        payload = {
            "paper": bool(is_paper),
            "updated_at": datetime.now(timezone.utc).isoformat(),
        }

        # Atomic writes: both succeed or neither do
        pipe = rc.pipeline(transaction=True)
        pipe.hset(f"user:{user_id}:settings", mapping={"trading_mode": display})
        pipe.set(f"user:{user_id}:mode", json.dumps(payload))
        pipe.execute()

        st.info("Trading mode persisted to Redis.")
        return True

    except Exception as e:
        st.warning(
            "Connected, but failed to persist trading mode to Redis. "
            f"Error: {e}\n\n{traceback.format_exc()}"
        )
        return False

def require_subscription(user_id: str) -> bool:
    """Gate trading pages. Return True if subscribed; otherwise show CTA and return False."""
    if not user_id:
        return False
    if user_has_active_subscription(user_id):
        return True

    st.error("Your subscription is inactive.")
    st.info(
        "You can still log in, manage your profile, and add API keys. "
        "Activate a subscription to access the dashboard and trading features."
    )
    # Optional: inline subscribe button
    if st.button("Activate Subscription"):
        try:
            rc = get_redis_client()
            if rc:
                st.success("Subscription activated. Reloading…")
                st.rerun()
        except Exception as e:
            st.warning(f"Could not activate: {e}")
    return False

# --- Alpaca credentials & initialization helpers (Paper/Live switch ready) ---

from datetime import datetime
import json

def _alpaca_hash_key(user_id: str) -> str:
    """Single hash where we store both paper & live fields for the user."""
    uid = (user_id or "").strip().lower()
    if not uid:
        raise ValueError("user_id is required")
    return f"user:{uid}:alpaca"

def save_alpaca_credentials(
    user_id: str,
    api_key_paper: str | None = None,
    secret_key_paper: str | None = None,
    api_key_live: str | None = None,
    secret_key_live: str | None = None,
    paper_base_url: str | None = None,
    live_base_url: str | None = None,
) -> bool:
    """
    Save Paper & Live Alpaca credentials to Redis.
    Only overwrites fields explicitly provided (None means "leave as is").
    """
    if not user_id:
        st.error("Missing user_id.")
        return False
    if redis_client is None:
        st.error("Redis client is not initialized.")
        return False

    try:
        current = load_alpaca_credentials(user_id, ensure_keys=True) or {}

        def _norm(val, fallback_key):
            if val is None:
                return current.get(fallback_key, "")
            return str(val).strip()

        payload = {
            "api_key_paper":     _norm(api_key_paper,    "api_key_paper"),
            "secret_key_paper":  _norm(secret_key_paper, "secret_key_paper"),
            "api_key_live":      _norm(api_key_live,     "api_key_live"),
            "secret_key_live":   _norm(secret_key_live,  "secret_key_live"),
            # store base URLs too (optional; env will still be fallback)
            "paper_base_url":    _norm(paper_base_url,   "paper_base_url"),
            "live_base_url":     _norm(live_base_url,    "live_base_url"),
            "updated_at":        datetime.utcnow().isoformat(),
        }

        key = _alpaca_hash_key(user_id)
        redis_client.hset(key, mapping=payload)  # Upstash returns 0 even on success sometimes
        return True

    except Exception as e:
        st.error(f"Failed to save credentials: {e}")
        return False

# --- Minimal initializer used by Settings/Admin to test & attach Alpaca client ---
def initialize_alpaca_api(api_key: str, secret_key: str, base_url: str) -> bool:
    """
    Create/attach an Alpaca REST client via common.api_manager and verify it.
    Returns True on success, False otherwise.
    """
    import os
    from common import api_manager
    from common.config import config as _cfg

    # Normalize base URL (accepts tokens like "paper"/"live" or raw URLs)
    def _norm_base(bu: str) -> str:
        if not bu:
            return "https://paper-api.alpaca.markets"
        s = str(bu).strip()
        low = s.lower()
        if not low.startswith("http"):
            if "paper" in low:
                return "https://paper-api.alpaca.markets"
            if "live" in low or "api.alpaca.markets" in low:
                return "https://api.alpaca.markets"
        if low.startswith("http"):
            return s
        return "https://paper-api.alpaca.markets"

    bu = _norm_base(base_url)

    # Feed defaults (safe if already set)
    if not getattr(_cfg, "ALPACA_FEED", None):
        setattr(_cfg, "ALPACA_FEED", os.getenv("ALPACA_FEED", "iex"))

    # Set config values that api_manager reads
    _cfg.ALPACA_API_KEY = (api_key or "").strip()
    _cfg.ALPACA_SECRET_KEY = (secret_key or "").strip()
    _cfg.ALPACA_BASE_URL = bu
    _cfg.PAPER_TRADING_MODE = ("paper" in bu.lower())

    # Re/initialize the shared client
    try:
        api_manager.api = None  # ensure a clean reinit
    except Exception:
        pass

    client = None
    try:
        # Prefer the same path your worker uses if available
        client = api_manager.reinitialize_api()
    except Exception:
        try:
            client = api_manager.initialize_api(force=True)
        except Exception:
            client = None

    if client is None:
        return False

    # Sanity check auth
    try:
        acct = api_manager.safe_api_call(client.get_account)
        if not acct:
            return False
    except Exception:
        return False

    # Attach to Streamlit session for immediate use in the UI
    try:
        st.session_state["alpaca_api"] = client
    except Exception:
        pass

    # Enable feed fallback (IEX->SIP) if your manager supports it
    try:
        api_manager.enable_alpaca_feed_fallback()
    except Exception:
        pass

    return True

def load_alpaca_credentials(user_id: str, *, ensure_keys: bool = True, migrate_legacy: bool = True) -> dict:
    """
    Load Paper & Live Alpaca credentials from Redis (with optional legacy migration).
    Returns dict with guaranteed keys:
      api_key_paper, secret_key_paper, api_key_live, secret_key_live, paper_base_url, live_base_url
    """
    defaults = {
        "api_key_paper": "",
        "secret_key_paper": "",
        "api_key_live": "",
        "secret_key_live": "",
        "paper_base_url": "",
        "live_base_url": "",
    }

    if not user_id:
        st.error("❌ Missing user_id.")
        return defaults
    if redis_client is None:
        st.error("Redis client is not initialized.")
        return defaults

    try:
        key = _alpaca_hash_key(user_id)
        raw = redis_client.hgetall(key) or {}
        # decode bytes safely
        data = {}
        for k, v in raw.items():
            if isinstance(k, (bytes, bytearray)):
                k = k.decode("utf-8", "ignore")
            if isinstance(v, (bytes, bytearray)):
                v = v.decode("utf-8", "ignore")
            data[str(k)] = ("" if v is None else str(v).strip())

        # --- Migrate legacy one-side storage if present (api_key/secret_key/base_url) ---
        if migrate_legacy and ("api_key" in data or "secret_key" in data or "base_url" in data):
            base_url = (data.get("base_url") or "").lower()
            is_paper = "paper" in base_url
            if is_paper:
                data.setdefault("api_key_paper", data.get("api_key", ""))
                data.setdefault("secret_key_paper", data.get("secret_key", ""))
                data.setdefault("paper_base_url", data.get("base_url", ""))
            else:
                data.setdefault("api_key_live", data.get("api_key", ""))
                data.setdefault("secret_key_live", data.get("secret_key", ""))
                data.setdefault("live_base_url", data.get("base_url", ""))

            normalized = {
                "api_key_paper":    data.get("api_key_paper", ""),
                "secret_key_paper": data.get("secret_key_paper", ""),
                "api_key_live":     data.get("api_key_live", ""),
                "secret_key_live":  data.get("secret_key_live", ""),
                "paper_base_url":   data.get("paper_base_url", ""),
                "live_base_url":    data.get("live_base_url", ""),
                "updated_at":       datetime.utcnow().isoformat(),
            }
            try:
                redis_client.hset(key, mapping=normalized)
            except Exception:
                pass  # non-fatal

        if ensure_keys:
            for k in defaults.keys():
                data.setdefault(k, "")

        return {
            "api_key_paper":    data.get("api_key_paper", ""),
            "secret_key_paper": data.get("secret_key_paper", ""),
            "api_key_live":     data.get("api_key_live", ""),
            "secret_key_live":  data.get("secret_key_live", ""),
            "paper_base_url":   data.get("paper_base_url", ""),
            "live_base_url":    data.get("live_base_url", ""),
        }

    except Exception as e:
        st.error(f"Failed to load credentials: {e}")
        return defaults

def _normalize_alpaca_base_url(base_url: str) -> str:
    """
    Accepts 'paper'/'live' tokens or raw URLs.
    Ensures https:// scheme and maps known tokens to official endpoints.
    """
    ALPACA_BASES = {
        "paper": "https://paper-api.alpaca.markets",
        "live":  "https://api.alpaca.markets",
    }
    if not base_url:
        return ALPACA_BASES["paper"]

    bu = str(base_url).strip()
    lower = bu.lower()

    if lower in {"paper", "paper-api", "paper_api"}:
        return ALPACA_BASES["paper"]
    if lower in {"live", "api", "live-api", "live_api"}:
        return ALPACA_BASES["live"]

    if not lower.startswith("http://") and not lower.startswith("https://"):
        bu = "https://" + bu
    return bu

# --- persist trading mode (paper/live) ---------------------------------------
def _persist_trading_mode(user_id: str, is_paper: bool, display: str | None = None) -> None:
    """
    Save the user's trading mode in Redis (and session/config as fallback).
    Creates/updates:
      - key:   user:{uid}:mode                 -> {"paper": bool, "display": str, "updated_at": iso}
      - hkey:  user:{uid}:settings.trading_mode -> "Paper Trading" or "Live Trading"
    Also mirrors into st.session_state["trading_mode_display"] and config.PAPER_TRADING_MODE.
    """
    try:
        import json
        from datetime import datetime
        import streamlit as st  # optional; we guard below
    except Exception:
        json = None
        datetime = None
        st = None

    # resolve display label
    mode_label = display or ("Paper Trading" if is_paper else "Live Trading")

    # write to Redis if available
    rc = None
    try:
        from common.utils.redis_cache import get_redis_client
        rc = get_redis_client()
    except Exception:
        rc = None

    try:
        if rc and json and datetime:
            payload = {"paper": bool(is_paper), "display": mode_label, "updated_at": datetime.utcnow().isoformat()}
            rc.set(f"user:{user_id}:mode", json.dumps(payload))
            rc.hset(f"user:{user_id}:settings", "trading_mode", mode_label)
    except Exception:
        # Non-fatal: UI will still have session/config mirrors
        pass

    # mirror into session for UI
    try:
        if st is not None:
            st.session_state["trading_mode_display"] = mode_label
            st.session_state["paper_trading"] = bool(is_paper)
    except Exception:
        pass

    # mirror into config so worker/UI logic can read a sane default immediately
    try:
        from common.config import config as _cfg
        _cfg.PAPER_TRADING_MODE = bool(is_paper)
    except Exception:
        pass

    # optional: quick log (won't crash if logger unavailable)
    try:
        from common.logger import logger  # if you have a shared logger
        logger.info(f"🔧 Mode persisted for {user_id}: {mode_label}")
    except Exception:
        pass

def initialize_alpaca_for_mode(user_id: str, mode: str) -> bool:
    """
    Switch to Paper or Live (Admin action):
      - Reads the correct keypair from Redis
      - Persists chosen mode to Redis (so the worker picks it up)
      - Writes creds into common.config for the selected scope
      - Reinitializes the Alpaca client via common.api_manager
      - Sets session flags (configured/env/sip_ok) for the UI
    """
    import json
    import os
    import streamlit as st
    from common.config import config as _cfg
    from common import api_manager

    # ---- helpers (inline so we don't rely on external defs) ----
    def _get_rc():
        try:
            from common.utils.redis_cache import get_redis_client
            return get_redis_client()
        except Exception:
            return None

    def _persist_mode(uid: str, is_paper: bool, display: str):
        """Write both the compact 'mode' doc and the legacy settings field."""
        rc = _get_rc()
        if not rc:
            return
        try:
            rc.set(f"user:{uid}:mode", json.dumps({"paper": bool(is_paper), "display": display}))
            # legacy/compat for other code paths
            rc.hset(f"user:{uid}:settings", "trading_mode", display)
        except Exception:
            pass

    def _read_creds(uid: str, is_paper: bool):
        """Pull Admin-saved credentials from Redis (supports both field name styles)."""
        rc = _get_rc()
        h = {}
        try:
            h = rc.hgetall(f"user:{uid}:alpaca") if rc else {}
            h = h or {}
        except Exception:
            h = {}
        if is_paper:
            key  = h.get("paper_api_key")   or h.get("api_key_paper")    or ""
            sec  = h.get("paper_secret_key") or h.get("secret_key_paper") or ""
            base = h.get("paper_base_url")  or "https://paper-api.alpaca.markets"
        else:
            key  = h.get("live_api_key")    or h.get("api_key_live")     or ""
            sec  = h.get("live_secret_key") or h.get("secret_key_live")  or ""
            base = h.get("live_base_url")   or "https://api.alpaca.markets"
        return key.strip(), sec.strip(), base.strip()

    def _apply_config(is_paper: bool, key: str, sec: str, base: str):
        """Write credentials into the shared config object."""
        if is_paper:
            _cfg.PAPER_TRADING_MODE = True
            _cfg.ALPACA_PAPER_API_KEY = key
            _cfg.ALPACA_PAPER_SECRET_KEY = sec
            _cfg.ALPACA_PAPER_BASE_URL = base or "https://paper-api.alpaca.markets"
        else:
            _cfg.PAPER_TRADING_MODE = False
            _cfg.ALPACA_LIVE_API_KEY = key
            _cfg.ALPACA_LIVE_SECRET_KEY = sec
            _cfg.ALPACA_LIVE_BASE_URL = base or "https://api.alpaca.markets"

        # Ensure feed set (IEX default unless you override)
        if not getattr(_cfg, "ALPACA_FEED", None):
            _cfg.ALPACA_FEED = os.getenv("ALPACA_FEED", "iex")

    # ---- resolve target mode ----
    label = (mode or "").strip().lower()
    is_paper = label in {"paper", "paper trading", "paper_trading", "paper-mode"}
    scope = "paper" if is_paper else "live"
    display = "Paper Trading" if is_paper else "Live Trading"

    # ---- load creds saved in Admin ----
    api_key, secret_key, base_url = _read_creds(user_id, is_paper)
    if not api_key or not secret_key:
        st.error(f"Missing {display} credentials. Please add them on **Admin → Alpaca API Credentials**.")
        st.session_state["alpaca_configured"] = False
        st.session_state["alpaca_sip_ok"] = False
        return False

    # ---- persist mode first (worker reads this) ----
    _persist_mode(user_id, is_paper, display)

    # ---- write creds to config & (re)initialize client ----
    try:
        _apply_config(is_paper, api_key, secret_key, base_url)

        # Some codebases have reinitialize_api(scope=...), others no-arg. Try both.
        client = None
        try:
            client = api_manager.reinitialize_api(scope=scope)
        except TypeError:
            client = api_manager.reinitialize_api()
        except Exception:
            client = None

        if client is None:
            # fallback: ensure we at least return whatever api_manager has
            client = api_manager.get_api()

        if client is None:
            st.error(f"Failed to initialize Alpaca API for {display}.")
            st.session_state["alpaca_configured"] = False
            st.session_state["alpaca_sip_ok"] = False
            return False

        # Health check
        acct = api_manager.safe_api_call(client.get_account)
        if acct is None:
            st.error(f"Could not verify {display} account (network/permissions).")
            st.session_state["alpaca_configured"] = False
            st.session_state["alpaca_sip_ok"] = False
            return False

        # SIP permission check (non-fatal)
        sip_ok = True
        try:
            _ = api_manager.safe_api_call(client.get_latest_quote, "AAPL")
            sip_ok = bool(_)
        except Exception as e2:
            m = str(e2).lower()
            if "403" in m or "permission" in m or "subscription" in m:
                sip_ok = False

        # Mirror into session so Dashboard sees the live client
        st.session_state["alpaca_api"] = client
        st.session_state["alpaca_configured"] = True
        st.session_state["alpaca_env"] = scope
        st.session_state["trading_mode"] = display
        st.session_state["alpaca_sip_ok"] = sip_ok

        if not sip_ok:
            st.info(
                "Connected to Alpaca, but real-time market data (SIP) "
                "is not enabled. Live-data features may be limited."
            )

        st.success(f"Switched to {display}")
        return True

    except Exception as e:
        st.error(f"Failed to initialize Alpaca API for {display}: {e}")
        st.session_state["alpaca_configured"] = False
        st.session_state["alpaca_sip_ok"] = False
        return False

def logout_user():
    """Logout user and clear session"""
    st.session_state["user_id"] = None
    st.session_state["logged_in"] = False
    st.session_state["alpaca_configured"] = False
    st.session_state["bot_running"] = False
    if "alpaca_api" in st.session_state:
        del st.session_state["alpaca_api"]
    st.rerun()

# === Main App Logic ===
def main():
    # -------- Safe imports / fallbacks --------
    import streamlit as st
    try:
        from streamlit_autorefresh import st_autorefresh
    except Exception:
        def st_autorefresh(**kwargs):  # no-op fallback
            return None

    # BEGIN PATCH: Global UI styling
    try:
        inject_base_css()
    except Exception:
        pass
    # END PATCH

    # -------- 1) Restore session or show login --------
    try:
        logged_in = bool(st.session_state.get("logged_in"))
    except Exception:
        logged_in = False

    if not logged_in:
        try:
            ok = bool(restore_session_from_cookie())
        except Exception:
            ok = False
        if not ok:
            show_login_page()
            return

    user_id = st.session_state.get("user_id")
    if not user_id:
        show_login_page()
        return
    try:
        from common.config import set_user_id as _set_user_id
        _set_user_id(user_id)
    except Exception:
        pass

    # Ensure email_on_file is available before nav/admin checks
    try:
        email_on_file = get_user_email(user_id)
    except Exception:
        email_on_file = None

    # -------- 2) Build nav (supports nav_override) --------
    page = "Dashboard"  # safe default to prevent UnboundLocalError

    pages = ["Dashboard", "Settings", "Model Stats", "Account"]

    # Determine whether this user has admin privileges (for admin-only tools inside the page)
    _admin_emails = globals().get("ADMIN_EMAILS", set()) or set()
    _email_norm = (email_on_file or "").strip().lower()
    is_admin = bool(_email_norm) and (_email_norm in _admin_emails)
    st.session_state["is_admin"] = is_admin

    if is_admin:
        pages.append("Admin")

    # Only show Subscription page when the user is not active
    try:
        show_sub = not _is_subscribed(user_id)
    except Exception:
        show_sub = True
    if show_sub and "Subscription" not in pages:
        pages.append("Subscription")

    nav_override = st.session_state.pop("nav_override", None)
    if nav_override in pages:
        st.session_state.pop("nav_page", None)
        default_page = nav_override
    else:
        default_page = st.session_state.get("nav_page") if st.session_state.get("nav_page") in pages else "Dashboard"

    default_index = pages.index(default_page)

    with st.sidebar:
        try:
            _uri = _logo_data_uri(_logo)
            _logo_html = (
                f"<img src='{_uri}' alt='SMKGPT logo' />"
                if _uri
                else "<div class='smk-logo-fallback'>S</div>"
            )
            st.markdown(
                f"""
                <div class="smk-sidebar-brand">
                  {_logo_html}
                  <div>
                    <div class="smk-sidebar-brand-name">SMKGPT</div>
                    <div class="smk-sidebar-brand-sub">DAY TRADING AI</div>
                  </div>
                </div>
                """,
                unsafe_allow_html=True,
            )
        except Exception:
            pass

        st.markdown("<div class='sidebar-title'>Workspace</div>", unsafe_allow_html=True)
        nav_labels = {
            "Dashboard": "◫  Dashboard",
            "Model Stats": "◇  Model Stats",
            "Settings": "⚙  Settings",
            "Account": "◎  Account",
            "Admin": "▣  Admin",
            "Subscription": "◈  Subscription",
        }
        page = st.radio(
            "Go to",
            pages,
            index=default_index,
            key="nav_page",
            label_visibility="collapsed",
            format_func=lambda item: nav_labels.get(item, item),
        )

        try:
            sub_active = bool(_is_subscribed(user_id))
        except Exception:
            sub_active = False
        mode_label = st.session_state.get("trading_mode") or "Not selected"
        display_identity = email_on_file or str(user_id)

        st.markdown(
            f"""
            <div class="smk-sidebar-card">
              <div class="sidebar-title" style="margin-left:0">Session</div>
              <div class="sidebar-sub">{display_identity}</div>
              <div class="smk-sidebar-row"><span>Subscription</span><strong>{'Active' if sub_active else 'Inactive'}</strong></div>
              <div class="smk-sidebar-row"><span>Mode</span><strong>{mode_label}</strong></div>
            </div>
            """,
            unsafe_allow_html=True,
        )

        st.write("")
        if st.button("Log out", use_container_width=True, key="sidebar_logout"):
            try:
                logout_everywhere()
            except Exception:
                pass
            try:
                st.session_state.clear()
            except Exception:
                pass
            st.rerun()

    # -------- 3) Auto-refresh for live views only --------
    if page == "Dashboard":
        try:
            if _is_subscribed(user_id):
                st_autorefresh(interval=60_000, key="auto_refresh")
        except Exception:
            # If subscription check fails (Redis down, etc.), still refresh dashboard
            st_autorefresh(interval=60_000, key="auto_refresh")

    # -------- 4) Banner (hide on Admin) --------
    if page != "Admin":
        try:
            render_site_banner()
        except Exception:
            pass

    # -------- 5) Email required (except Admin/Subscription) --------
    try:
        email_on_file = get_user_email(user_id)
    except Exception:
        # fallback: try Redis directly if helper not present
        try:
            from common.utils.redis_cache import get_redis_client
            rc = get_redis_client()
            email_on_file = rc.get(f"user:{user_id}:email") if rc else None
        except Exception:
            email_on_file = None

    if (not email_on_file) and (page not in {"Admin", "Subscription"}):
        st.warning("Please add your contact email before continuing.")
        st.session_state["nav_override"] = "Admin"
        show_admin_page(user_id)
        st.stop()

    # -------- 6) Alpaca configured flag for sidebar --------
    try:
        from common.alpaca_utils import load_alpaca_credentials
    except Exception:
        load_alpaca_credentials = lambda _uid: {}  # type: ignore

    creds = load_alpaca_credentials(user_id) or {}
    has_session_client = bool(st.session_state.get("alpaca_api"))
    has_saved_creds = any([
        creds.get("api_key_paper"), creds.get("secret_key_paper"),
        creds.get("api_key_live"),  creds.get("secret_key_live"),
    ])
    st.session_state["alpaca_configured"] = bool(has_session_client or has_saved_creds)

    with st.sidebar:
        if st.session_state.get("alpaca_configured"):
            st.success("Alpaca: Connected")
            try:
                from common.config import config as _cfg
                st.caption(f"Feed: {getattr(_cfg, 'ALPACA_FEED', 'iex').upper()}")
            except Exception:
                pass
        else:
            st.warning("Alpaca: Not configured")
            if st.button("Connect Alpaca"):
                st.session_state["nav_override"] = "Account"
                st.rerun()

    # -------- 7) Subscription-gated pages (single gate) --------
    sub_protected = {"Dashboard", "Model Stats"}
    try:
        has_active_sub = bool(user_has_active_subscription(user_id))
    except Exception:
        # Optional fallback to a softer gate if your helper differs
        try:
            has_active_sub = bool(require_subscription(user_id))
        except Exception:
            has_active_sub = False  # fail closed when subscription state cannot be verified

    if page in sub_protected and not has_active_sub:
        st.session_state["nav_override"] = "Subscription"
        show_subscription_page(user_id)
        return

    # -------- 8) Alpaca-gated pages --------
    alpaca_protected = {"Dashboard", "Model Stats"}
    if page in alpaca_protected and not st.session_state.get("alpaca_configured"):
        show_settings_page(user_id)
        return

    # -------- 9) Query param handling (password reset deep-link) --------
    token = None
    try:
        qp = st.query_params
        token = qp.get("reset") or qp.get("reset_token")
        if isinstance(token, list):
            token = token[0] if token else None
    except Exception:
        try:
            params = st.experimental_get_query_params()
            tlist = params.get("reset") or params.get("reset_token")
            token = tlist[0] if tlist else None
        except Exception:
            token = None

    if token:
        try:
            render_password_reset_view(token)
            return
        except Exception:
            # If the dedicated view is not present, fall back to Login page expander
            st.info("Open the Login page and use the Forgot password section with your token.")
            show_login_page()
            return

    # -------- 10) Route --------
    if page == "Dashboard":
        show_dashboard_page(user_id)
    elif page == "Settings":
        show_settings_page(user_id)
    elif page == "Model Stats":
        show_model_stats_page(user_id)
    elif page == "Account":
        show_admin_page(user_id)
    elif page == "Admin":
        show_admin_page(user_id)
    elif page == "Subscription":
        show_subscription_page(user_id)
        
def show_subscription_page(user_id: str):
    """Subscription & billing (Stripe Payment Link + Billing Portal)"""
    import os
    from urllib.parse import urlencode

    # Optional helpers (guarded imports)
    try:
        from common.subscriptions import build_stripe_payment_link
    except Exception:
        build_stripe_payment_link = None
    try:
        from common.billing import create_billing_portal_session
    except Exception:
        create_billing_portal_session = None

    from common.subscription_manager import subscription_manager
    from common.utils.redis_cache import get_redis_client

    # At the top of show_subscription_page (after imports)
    try:
        qp = st.query_params
        checkout_flag = (qp.get("checkout") or [""])[0]
    except Exception:
        # Older Streamlit fallback
        qp = st.experimental_get_query_params()
        checkout_flag = (qp.get("checkout") or [""])[0]

    if checkout_flag == "success":
        st.success("Payment completed! Your account will activate shortly (webhook).")
        try:
            st.query_params.clear()
        except Exception:
            st.experimental_set_query_params(nav="Subscription")
    elif checkout_flag == "cancel":
        st.info("Checkout canceled. No changes were made.")
        try:
            st.query_params.clear()
        except Exception:
            st.experimental_set_query_params(nav="Subscription")

    PORTAL_RETURN = (
        os.getenv("STRIPE_PORTAL_RETURN_URL")
        or os.getenv("APP_URL")
        or os.getenv("APP_BASE_URL")
        or ""
    )
    GENERIC_PORTAL_LOGIN = os.getenv("STRIPE_PORTAL_LOGIN_URL", "").strip()  # optional p/login link

    st.markdown("## Subscription")
    st.write("An active subscription is required to unlock live trading and the full dashboard.")

    # ---- Redis + subscription status (prefer direct Redis flag to avoid false 'Active') ----
    rc = get_redis_client()
    is_active = False
    try:
        if rc:
            is_active = (rc.get(f"user:{user_id}:active") == "true")
        else:
            # Fallback to manager if Redis is not available
            is_active = bool(subscription_manager.check_user_subscription(user_id))
    except Exception:
        is_active = False

    st.metric("Status", "Active" if is_active else "Inactive")
    st.divider()

    # --- Actions row ---
    col_checkout, col_portal = st.columns(2)

    # ==============================
    # Checkout (Stripe Payment Link)
    # ==============================
    with col_checkout:
        st.subheader("Start / Upgrade Plan")

        # Email on file (best-effort) for prefill
        email_on_file = None
        try:
            from common.utils.user_profile import get_user_email as _get_email
            email_on_file = _get_email(user_id)
        except Exception:
            try:
                email_on_file = rc.get(f"user:{user_id}:email") if rc else None
            except Exception:
                email_on_file = None

        # Preferred: central helper; else build from env Payment Link
        if build_stripe_payment_link:
            checkout_url = build_stripe_payment_link(user_id, email_on_file)
        else:
            base = (
                os.getenv("STRIPE_PAYMENT_LINK")
                or os.getenv("STRIPE_DIRECT_CHECKOUT_URL")
                or ""  # leave blank if you only allow portal-based changes
            ).strip()
            if base:
                params = {"client_reference_id": user_id}
                if email_on_file:
                    params["prefilled_email"] = email_on_file
                sep = "&" if "?" in base else "?"
                checkout_url = f"{base}{sep}{urlencode(params)}"
            else:
                checkout_url = ""

        if checkout_url:
            st.link_button(
                "Subscribe with Stripe" if not is_active else "Change Plan (Stripe)",
                url=checkout_url,
                type="primary",
                width="stretch",
            )
            st.caption("You’ll be redirected to a secure Stripe page. After payment, your account activates automatically.")
        else:
            st.caption("Checkout link not configured. Set STRIPE_PAYMENT_LINK or use the Billing Portal below.")

    # =================
    # Billing portal
    # =================
    with col_portal:
        st.subheader("Manage Billing")

        # Read customer id stored by your webhook (primary) or legacy key
        customer_id = None
        try:
            if rc:
                customer_id = (
                    rc.hget(f"user:{user_id}:billing", "stripe_customer_id")
                    or rc.get(f"user:{user_id}:customer_id")
                )
        except Exception:
            customer_id = None

        if customer_id:
            # Prefer a per-customer session (no login step)
            portal_url = None
            if create_billing_portal_session and PORTAL_RETURN:
                try:
                    portal_url = create_billing_portal_session(customer_id, PORTAL_RETURN)
                except Exception:
                    portal_url = None

            # Fallback to Stripe SDK if helper not available
            if not portal_url and PORTAL_RETURN:
                try:
                    import stripe
                    stripe.api_key = os.getenv("STRIPE_SECRET_KEY", "")
                    if stripe.api_key:
                        sess = stripe.billing_portal.Session.create(
                            customer=customer_id,
                            return_url=PORTAL_RETURN,
                        )
                        portal_url = sess.url
                except Exception:
                    portal_url = None

            if portal_url:
                st.link_button("Open Billing Portal", portal_url, width="stretch")
                st.caption("Update payment methods, view invoices, or cancel your subscription.")
            elif GENERIC_PORTAL_LOGIN:
                st.link_button("Open Billing Portal (Login)", GENERIC_PORTAL_LOGIN, width="stretch")
                st.caption("Use your email to receive a secure sign-in link.")
            else:
                st.caption("Billing Portal unavailable — set STRIPE_SECRET_KEY + STRIPE_PORTAL_RETURN_URL or STRIPE_PORTAL_LOGIN_URL.")
        else:
            # No customer yet — show generic portal login if you have one
            if GENERIC_PORTAL_LOGIN:
                st.link_button("Open Billing Portal (Login)", GENERIC_PORTAL_LOGIN, width="stretch")
                st.caption("After your first checkout we’ll link you directly to your portal.")
            else:
                st.caption("Billing Portal will be available after your first successful checkout.")

def show_login_page():
    """Login/Signup with legal acceptance and optional password reset."""
    import os
    import re
    import json
    import sys
    import secrets
    from datetime import datetime, timedelta
    from pathlib import Path

    import streamlit as st
    # Branding on login page
    try:
        _uri = _logo_data_uri(_logo)
        if _uri:
            st.markdown(
                f"<div style='display:flex;justify-content:center;margin:14px 0 6px 0;'>"
                f"<img src='{_uri}' alt='logo' style='width:120px;height:120px;border-radius:26px;object-fit:cover;'/>"
                f"</div>",
                unsafe_allow_html=True
            )
    except Exception:
        pass

    try:
        from alpaca_trade_api.rest import REST
    except Exception:
        REST = None  # allow page to render even if alpaca lib is missing

    # ------------------------------------------------------------------
    # Import path setup so `common.*` and `services.web.*` resolve reliably
    # ------------------------------------------------------------------
    APP_DIR = Path(__file__).resolve().parent           # e.g., .../services/web
    SERVICES_DIR = APP_DIR.parent                       # e.g., .../services
    REPO_ROOT = SERVICES_DIR.parent                     # repo root (one level above services)

    candidate_sys_paths = {
        APP_DIR,                                        # services/web
        SERVICES_DIR,                                   # services
        REPO_ROOT,                                      # repo root
        REPO_ROOT / "common",                           # common
        REPO_ROOT / "services",                         # services (explicit)
        REPO_ROOT / "services" / "web",                 # services/web (explicit)
    }
    for p in candidate_sys_paths:
        p_str = str(p)
        if p.exists() and p_str not in sys.path:
            sys.path.insert(0, p_str)

    # ------------------------------------------------------------------
    # Local imports with fallbacks
    # ------------------------------------------------------------------
    try:
        from common import api_manager
    except Exception:
        api_manager = None

    try:
        from common.utils.redis_cache import get_redis_client
    except Exception:
        def get_redis_client():
            return None  # permissive fallback

    # Auth import shim: prefer package path, fall back to local, then to no-ops
    _check_auth_health_core = None
    try:
        from services.web.auth import (
            authenticate_user_with_reason,
            create_user_with_reason,
            login_user,
            create_user_session,
            check_auth_health as _check_auth_health_core,
        )
        try:
            from services.web.auth import set_user_password  # optional
        except Exception:
            def set_user_password(_u, _pw):
                return False
    except Exception:
        try:
            from auth import (
                authenticate_user_with_reason,
                create_user_with_reason,
                login_user,
                create_user_session,
                check_auth_health as _check_auth_health_core,
            )
            try:
                from auth import set_user_password  # optional
            except Exception:
                def set_user_password(_u, _pw):
                    return False
        except Exception:
            # Minimal shims if module path differs or auth package not available
            def authenticate_user_with_reason(u, p): return (False, "server_unavailable")
            def create_user_with_reason(u, p):       return (False, "server_unavailable")
            def login_user(u):                        return False
            def set_user_password(u, new_pw):        return False
            _check_auth_health_core = None

    # Optional legal helper
    try:
        from common.legal import record_legal_consent  # (user_id, version:str, source:str)
    except Exception:
        record_legal_consent = None  # type: ignore

    rc = get_redis_client()

    # ------------------------------------------------------------------
    # Legal docs loader (terms/privacy) with robust search
    # ------------------------------------------------------------------
    def _read_md_from(dir_path: Path, name: str) -> str | None:
        try:
            p = (dir_path / name)
            return p.read_text(encoding="utf-8") if p.exists() and p.is_file() else None
        except Exception:
            return None

    def _extract_version(md_text: str) -> str:
        try:
            head = "\n".join(md_text.splitlines()[:25])
            m = re.search(r"(?im)^\s*version\s*:\s*([^\n]+)\s*$", head)
            return m.group(1).strip() if m else "1.0"
        except Exception:
            return "1.0"

    # Where to look for legal docs, in order:
    # 1) env LEGAL_DIR
    # 2) services/web/legal (next to this app)
    # 3) services/legal (one level up)
    # 4) repo-root/legal (two levels up)
    LEGAL_DIR = None
    env_dir = os.getenv("LEGAL_DIR", "").strip()
    if env_dir:
        LEGAL_DIR = Path(env_dir).resolve()

    if not LEGAL_DIR or not LEGAL_DIR.exists():
        for candidate in [
            APP_DIR / "legal",
            SERVICES_DIR / "legal",
            REPO_ROOT / "legal",
        ]:
            if candidate.exists() and candidate.is_dir():
                LEGAL_DIR = candidate
                break

    # Fallback constants if you defined them elsewhere in the file
    try:
        TERMS_FALLBACK = TERMS_MD  # type: ignore[name-defined]
    except Exception:
        TERMS_FALLBACK = "# Terms of Service\n\n(terms.md missing)\n"
    try:
        PRIVACY_FALLBACK = PRIVACY_MD  # type: ignore[name-defined]
    except Exception:
        PRIVACY_FALLBACK = "# Privacy Policy\n\n(privacy.md missing)\n"

    terms_md = None
    privacy_md = None
    if LEGAL_DIR and LEGAL_DIR.exists():
        terms_md = _read_md_from(LEGAL_DIR, "terms.md")
        privacy_md = _read_md_from(LEGAL_DIR, "privacy.md")

    terms_md = terms_md or TERMS_FALLBACK
    privacy_md = privacy_md or PRIVACY_FALLBACK

    terms_ver = _extract_version(terms_md)
    privacy_ver = _extract_version(privacy_md)

    # ------------------------------------------------------------------
    # Unified auth health (uses auth.check_auth_health if available; else Redis ping)
    # ------------------------------------------------------------------
    def _check_auth_health_safe():
        if callable(_check_auth_health_core):
            try:
                out = _check_auth_health_core()
                if isinstance(out, tuple):
                    ok = bool(out[0])
                    reason = str(out[1]) if len(out) > 1 else ("ok" if ok else "unknown")
                    return ok, reason
                return (bool(out), "ok" if out else "false")
            except Exception as e:
                return False, f"auth_exception:{e.__class__.__name__}"
        try:
            if rc:
                rc.ping()
                return True, "ok"
            return False, "redis_client_unavailable"
        except Exception as e:
            return False, f"redis_error:{e.__class__.__name__}"

    auth_ok, auth_reason = _check_auth_health_safe()
    bits = []
    if "(terms.md missing)" in terms_md:
        bits.append("(terms.md missing)")
    if "(privacy.md missing)" in privacy_md:
        bits.append("(privacy.md missing)")
    suffix = (" " + " ".join(bits)) if bits else ""

    st.caption(f"Auth status: {'Connected' if auth_ok else 'Not connected'}{'' if auth_ok else f' ({auth_reason})'}{suffix}")
    st.markdown(
        '<div class="main-header"><h1>AI Trading Bot</h1><p>Login to access your dashboard</p></div>',
        unsafe_allow_html=True
    )

    # ------------------------------------------------------------------
    # Local compat setter for password updates (used if set_user_password is unavailable)
    # ------------------------------------------------------------------
    def _set_user_password_compat(uid: str, new_password: str) -> bool:
        if not rc:
            return False
        try:
            try:
                import bcrypt
                hashed = bcrypt.hashpw(new_password.encode("utf-8"), bcrypt.gensalt()).decode("utf-8")
            except Exception:
                import hashlib
                hashed = hashlib.sha256(new_password.encode("utf-8")).hexdigest()
            key = f"user:{uid}"
            raw = rc.get(key)
            obj = json.loads(raw) if raw else {}
            obj["password"] = hashed
            rc.set(key, json.dumps(obj))
            try:
                rc.set(f"user:{uid}:password_hash", hashed)
            except Exception:
                pass
            return True
        except Exception:
            return False

    # ---------- Two columns: Login | Signup ----------
    col1, col2 = st.columns(2)

    # =========================
    # Login
    # =========================
    with col1:
        st.subheader("Login")
        with st.form(key="login_form"):
            username = st.text_input("Username", key="login_username")
            password = st.text_input("Password", type="password", key="login_password")
            login_submitted = st.form_submit_button("Login", width="stretch")

            if login_submitted:
                with st.spinner("Logging in..."):
                    try:
                        ok, reason = authenticate_user_with_reason(username, password)
                    except Exception as e:
                        st.error(f"authenticate_user_with_reason crashed: {e}")
                        ok, reason = False, "error"

                    if os.getenv("SHOW_AUTH_DEBUG", "0").strip().lower() in ("1", "true", "yes", "on"):
                        st.caption(f"auth.debug: reason={reason!r}")

                    if ok:
                        try:
                            if login_user(username):
                                # no TTL arg; create_user_session does its own expiry
                                create_persistent_session(username)
                                st.success("Login successful.")
                                st.rerun()
                            else:
                                st.error("login_user returned False.")
                        except Exception as e:
                            st.error(f"login_user/create_persistent_session failed: {e}")
                    else:
                        msg = {
                            "server_unavailable": "Auth server unavailable.",
                            "invalid_input": "Please enter both username and password.",
                            "not_found": "Username not found.",
                            "bad_password": "Invalid password.",
                            "error": "Unexpected error during login.",
                        }.get(str(reason), "Invalid username or password.")
                        st.error(msg)

        with st.expander("Forgot password?", expanded=False):
            # Issue and verify a one-time reset code via Klaviyo metric "Password Reset Requested"
            import json as _json
            import secrets as _secrets
            import hashlib as _hashlib
            import time as _time

            rc_loc = rc if 'rc' in locals() else None
            if rc_loc is None:
                try:
                    from common.utils.redis_cache import get_redis_client as _grc
                    rc_loc = _grc()
                except Exception:
                    rc_loc = None

            CODE_TTL_SEC = 600
            MAX_ATTEMPTS = 5
            RATE_LIMIT_WINDOW = 60
            RATE_LIMIT_MAX = 5

            def _email_to_user(email: str):
                if not rc_loc:
                    return None
                try:
                    return rc_loc.get(f"email:{email.strip().lower()}")
                except Exception:
                    return None

            def _send_reset_code_via_klaviyo(email: str, props: dict) -> bool:
                try:
                    from common.utils.marketing import klaviyo_track
                    klaviyo_track("Password Reset Requested", email, props)
                    return True
                except Exception:
                    return False

            def _dev_show_inline() -> bool:
                return os.getenv("DEBUG_SHOW_OTP", "0").lower() in ("1", "true", "yes", "on")

            # Request code
            with st.form("start_reset_form"):
                req_email = st.text_input("Account email", key="fp_email")
                send_code = st.form_submit_button("Send reset code", width="stretch")

            if send_code:
                if not req_email or "@" not in req_email:
                    st.error("Enter a valid email.")
                else:
                    uid = _email_to_user(req_email)
                    if not uid:
                        st.error("No account found for that email.")
                    else:
                        if rc_loc:
                            try:
                                rl_key = f"pwdreset:rl:{req_email.strip().lower()}"
                                cnt = rc_loc.incr(rl_key)
                                if cnt == 1:
                                    rc_loc.expire(rl_key, RATE_LIMIT_WINDOW)
                                if cnt > RATE_LIMIT_MAX:
                                    st.error("Too many requests. Please try again shortly.")
                                    st.stop()
                            except Exception:
                                pass

                        code = f"{_secrets.randbelow(10**6):06d}"
                        salt = _secrets.token_hex(8)
                        digest = _hashlib.sha256(f"{salt}:{code}".encode()).hexdigest()
                        payload = {
                            "user": uid,
                            "email": req_email.strip(),
                            "salt": salt,
                            "digest": digest,
                            "attempts": 0,
                            "ts": int(_time.time())
                        }

                        ok_store = False
                        if rc_loc:
                            try:
                                key = f"pwdreset:email:{req_email.strip().lower()}"
                                rc_loc.setex(key, CODE_TTL_SEC, _json.dumps(payload))
                                ok_store = True
                            except Exception as e:
                                st.error(f"Could not store reset code: {e}")

                        sent = _send_reset_code_via_klaviyo(req_email, {
                            "code": code,
                            "expires_in": "10 minutes",
                            "user_id": uid,
                        })

                        if sent and ok_store:
                            st.success("If an account exists for that email, a reset code has been sent.")
                        elif ok_store and _dev_show_inline():
                            st.info(f"DEV MODE: reset code is {code}")
                        else:
                            st.error("Could not send reset code. Please try again later.")

            # Verify code and set new password
            with st.form("finish_reset_form"):
                ver_email = st.text_input("Account email", key="fp_verify_email")
                ver_code = st.text_input("Reset code", key="fp_verify_code")
                new_pw   = st.text_input("New password", type="password", key="fp_new_pw")
                new_pw2  = st.text_input("Confirm new password", type="password", key="fp_new_pw2")
                complete = st.form_submit_button("Update password", width="stretch")

            if complete:
                if not ver_email or "@" not in ver_email:
                    st.error("Enter a valid email.")
                elif not ver_code or not new_pw:
                    st.error("Please enter the code and a new password.")
                elif new_pw != new_pw2:
                    st.error("Passwords do not match.")
                else:
                    if not rc_loc:
                        st.error("Password reset unavailable. Storage is offline.")
                    else:
                        try:
                            key = f"pwdreset:email:{ver_email.strip().lower()}"
                            raw = rc_loc.get(key)
                            if not raw:
                                st.error("Invalid or expired code.")
                            else:
                                data = json.loads(raw)
                                if int(data.get("attempts", 0)) >= MAX_ATTEMPTS:
                                    st.error("Too many attempts. Please request a new code.")
                                else:
                                    salt = data.get("salt", "")
                                    target = data.get("digest", "")
                                    calc = _hashlib.sha256(f"{salt}:{ver_code.strip()}".encode()).hexdigest()
                                    if calc != target:
                                        data["attempts"] = int(data.get("attempts", 0)) + 1
                                        try:
                                            ttl = rc_loc.ttl(key)
                                            ttl = ttl if isinstance(ttl, int) and ttl > 0 else CODE_TTL_SEC
                                        except Exception:
                                            ttl = CODE_TTL_SEC
                                        rc_loc.setex(key, ttl, json.dumps(data))
                                        st.error("Incorrect code.")
                                    else:
                                        uid = data.get("user")
                                        ok_change = False
                                        try:
                                            ok_change = bool(set_user_password(uid, new_pw))
                                        except Exception:
                                            ok_change = False
                                        if not ok_change:
                                            ok_change = _set_user_password_compat(uid, new_pw)
                                        if ok_change:
                                            rc_loc.delete(key)
                                            st.success("Password updated. You can now log in.")
                                        else:
                                            st.error("Could not update password. Please contact support.")
                        except Exception as e:
                            st.error(f"Reset failed: {e}")

    # =========================
    # Signup (Email + Name + Paper & Live Alpaca creds) with Legal acceptance
    # =========================
    with col2:
        st.subheader("Create Account")
        with st.form(key="signup_form"):
            # -----------------------------
            # Account (clean 2-column layout)
            # -----------------------------
            st.markdown("### Account")
            a1, a2 = st.columns(2)

            with a1:
                new_username = st.text_input("Username (required)", key="signup_username")
                new_password = st.text_input("Password (required)", type="password", key="signup_password")
                confirm_pw   = st.text_input("Confirm password", type="password", key="signup_password2")

            with a2:
                full_name = st.text_input("Full name (required)", placeholder="Jane Doe", key="signup_fullname")
                email     = st.text_input("Email (required)", placeholder="you@example.com", key="signup_email")

            st.markdown("---")

            # -----------------------------
            # Alpaca API credentials (tabs)
            # -----------------------------
            st.markdown("### Alpaca API credentials (required)")
            st.caption("Both Paper and Live keys are required. You can update these later in Account → Alpaca API Credentials.")

            t_paper, t_live = st.tabs(["Paper trading", "Live trading"])

            with t_paper:
                api_key_paper = st.text_input("Alpaca API Key (Paper)", type="password", key="signup_key_paper")
                sec_key_paper = st.text_input("Alpaca Secret Key (Paper)", type="password", key="signup_sec_paper")

            with t_live:
                api_key_live = st.text_input("Alpaca API Key (Live)", type="password", key="signup_key_live")
                sec_key_live = st.text_input("Alpaca Secret Key (Live)", type="password", key="signup_sec_live")

            st.markdown("---")

            # -----------------------------
            # Legal docs (single section)
            # -----------------------------
            # Terms/Privacy markdown is already loaded earlier in show_login_page() as terms_md/privacy_md
            terms_ver = _extract_version(terms_md) if terms_md else "?"
            privacy_ver = _extract_version(privacy_md) if privacy_md else "?"

            risk_txt, _ = load_legal_markdown("risk")
            refund_txt, _ = load_legal_markdown("refund")
            security_txt, _ = load_legal_markdown("security")

            risk_md = _fill_legal(risk_txt or (globals().get("RISK_MD") or ""))
            refund_md = _fill_legal(refund_txt or "")
            security_md = _fill_legal(security_txt or (globals().get("SECURITY_MD") or ""))

            if not risk_md:
                risk_md = "_Trading Risk Disclosure is currently unavailable. Please contact support._"
            if not refund_md:
                refund_md = "_Refund Policy is currently unavailable. Please contact support._"
            if not security_md:
                security_md = "_Security Overview is currently unavailable. Please contact support._"

            risk_ver = _extract_version(risk_md) if risk_md else terms_ver
            refund_ver = _extract_version(refund_md) if refund_md else terms_ver
            security_ver = _extract_version(security_md) if security_md else terms_ver

            with st.expander("View legal documents (required)", expanded=False):
                d1, d2, d3, d4, d5 = st.tabs(
                    ["Terms of Service", "Privacy Policy", "Trading Risk Disclosure", "Refund Policy", "Security Overview"]
                )
                with d1:
                    st.markdown(terms_md or "_Terms of Service not available._", unsafe_allow_html=False)
                with d2:
                    st.markdown(privacy_md or "_Privacy Policy not available._", unsafe_allow_html=False)
                with d3:
                    st.markdown(risk_md, unsafe_allow_html=False)
                with d4:
                    st.markdown(refund_md, unsafe_allow_html=False)
                with d5:
                    st.markdown(security_md, unsafe_allow_html=False)

            st.caption("To create an account, acceptance of all documents is required.")
            c1, c2 = st.columns(2)
            with c1:
                accept_terms = st.checkbox(f"I accept the Terms of Service (v{terms_ver})", key="acc_terms")
                accept_privacy = st.checkbox(f"I accept the Privacy Policy (v{privacy_ver})", key="acc_privacy")
            with c2:
                accept_risk = st.checkbox(f"I accept the Trading Risk Disclosure (v{risk_ver})", key="acc_risk")
                accept_refund = st.checkbox(f"I accept the Refund Policy (v{refund_ver})", key="acc_refund")
                accept_security = st.checkbox(f"I accept the Security Overview (v{security_ver})", key="acc_security")

            submitted = st.form_submit_button("Sign Up", use_container_width=True)

        if submitted:
            def _valid_email(x: str) -> bool:
                return bool(re.match(r"^[^@\s]+@[^@\s]+\.[^@\s]+$", str(x or "").strip()))

            if not new_username or not new_password:
                st.error("Please provide a username and password.")
                st.stop()
            if new_password != confirm_pw:
                st.error("Passwords do not match.")
                st.stop()
            if not full_name or not full_name.strip():
                st.error("Please enter your full name.")
                st.stop()
            if not _valid_email(email):
                st.error("Please enter a valid email address.")
                st.stop()
            if not all([accept_terms, accept_privacy, accept_risk, accept_refund, accept_security]):
                st.error("You must accept all legal documents (Terms, Privacy, Risk, Refund, Security) to create an account.")
                st.stop()
            if not api_key_paper or not sec_key_paper or not api_key_live or not sec_key_live:
                st.error("Alpaca Paper and Live API Keys & Secrets are required.")
                st.stop()

            # --- Validate BOTH Paper and Live credentials BEFORE creating the user ---
            if REST is None:
                st.error("alpaca-trade-api is not installed on the server.")
                st.stop()

            try:
                client_paper = REST(
                    key_id=api_key_paper.strip(),
                    secret_key=sec_key_paper.strip(),
                    base_url="https://paper-api.alpaca.markets",
                    api_version="v2",
                )
                _ = client_paper.get_account()
            except Exception as e:
                st.error(f"Paper credentials invalid: {e}")
                st.stop()

            try:
                client_live = REST(
                    key_id=api_key_live.strip(),
                    secret_key=sec_key_live.strip(),
                    base_url="https://api.alpaca.markets",
                    api_version="v2",
                )
                _ = client_live.get_account()
            except Exception as e:
                st.error(f"Live credentials invalid: {e}")
                st.stop()

            # --- Create the auth record ---
            try:
                ok, reason = create_user_with_reason(new_username, new_password)
            except Exception:
                ok, reason = (False, "server_unavailable")

            if not ok:
                msg = {
                    "server_unavailable": "Auth server unavailable. Check REDIS_URL and network.",
                    "invalid_input": "Please provide a username and password.",
                    "exists": "Username already exists.",
                    "store_error": "Could not save your account. Try again.",
                }.get(reason, "Sign-up failed.")
                st.error(msg)
                st.stop()

            # --- Persist profile + Alpaca creds to Redis ---
            if not rc:
                st.error("Could not save account profile (Redis unavailable).")
                st.stop()

            parts = full_name.strip().split()
            first_name = parts[0] if parts else ""
            last_name = " ".join(parts[1:]) if len(parts) > 1 else ""

            try:
                rc.set(f"user:{new_username}:email", email.strip())
                rc.hset(f"user:{new_username}:profile", mapping={
                    "email": email.strip(),
                    "full_name": full_name.strip(),
                    "first_name": first_name,
                    "last_name": last_name,
                })
                rc.set(
                    f"user:{new_username}:data",
                    json.dumps({"email": email.strip(), "full_name": full_name.strip(),
                                "first_name": first_name, "last_name": last_name})
                )
                rc.set(f"email:{email.strip().lower()}", new_username)

                rc.hset(f"user:{new_username}:alpaca", mapping={
                    "api_key_paper": api_key_paper.strip(),
                    "secret_key_paper": sec_key_paper.strip(),
                    "api_key_live": api_key_live.strip(),
                    "secret_key_live": sec_key_live.strip(),
                })

                rc.set(f"user:{new_username}:mode", json.dumps({"paper": True, "display": "Paper Trading"}))
                rc.hset(f"user:{new_username}:settings", mapping={"trading_mode": "Paper Trading"})

                ts = datetime.utcnow().isoformat()

                # Always store legacy acceptance map (backward compatibility / older gates)
                try:
                    rc.hset(
                        f"user:{new_username}:legal",
                        mapping={
                            "accepted": "true",
                            "terms_version": terms_ver,
                            "privacy_version": privacy_ver,
                            "ts": ts,
                        },
                    )
                except Exception:
                    pass

                # Optional external consent recorder (best-effort; should not gate storage)
                if record_legal_consent:
                    try:
                        record_legal_consent(
                            new_username,
                            version=f"terms:{terms_ver}|privacy:{privacy_ver}",
                            source="signup",
                        )
                    except Exception:
                        # Do not block account creation if recorder fails
                        pass

                # Persist per-document legal acceptance (required for Live Trading gating)
                try:
                    ver = (LEGAL_CTX.get("EFFECTIVE_DATE", "") or terms_ver)
                except Exception:
                    ver = terms_ver

                for slug in ("tos", "privacy", "risk", "refund", "security"):
                    try:
                        _save_legal_accept(new_username, slug, version=ver)
                    except Exception:
                        pass

            except Exception as e:
                st.error(f"Failed to save profile/keys: {e}")
                st.stop()

            # --- Klaviyo: identify + Account Created (best-effort) ---
            try:
                from common.utils.marketing import klaviyo_track, klaviyo_identify
                klaviyo_identify(email, {
                    "first_name": first_name,
                    "last_name": last_name,
                    "full_name": full_name.strip(),
                })
                klaviyo_track("Account Created", email, {
                    "user_id": new_username,
                    "environment": "paper+live_provided",
                })
            except Exception:
                pass

            # --- Attach Paper client to session by default ---
            try:
                if api_manager is not None:
                    api_manager.api = client_paper
                st.session_state["alpaca_api"] = client_paper
            except Exception:
                pass

            # --- Log them in, persist session, route to Admin ---
            try:
                if login_user(new_username):
                    create_persistent_session(new_username)  # no TTL arg
                    st.session_state["alpaca_configured"] = True
                    st.session_state["nav_override"] = "Account"
                    st.success("Account created. Let's finish setup in Account.")
                    st.rerun()
            except Exception:
                pass

            st.success("Account created. Please log in.")

    # =========================
    # Inline Alpaca setup guide (below both columns)
    # =========================
    st.markdown("---")
    with st.expander("How to get your Alpaca API keys (step-by-step)", expanded=False):
        st.markdown(
            """
**Step 1 — Create your Alpaca account**
- Go to <https://alpaca.markets/> and sign up.
- To simulate first: enable **Paper Trading** in the dashboard.

**Step 2 — Generate API keys**
1. In the Alpaca dashboard, click **Your API Keys** (key icon).
2. Generate **Paper** keys *and* **Live** keys.
3. Copy both the **API Key** and **Secret Key** (secret shows **once**).

**Base URLs**
- Paper: `https://paper-api.alpaca.markets`  
- Live:  `https://api.alpaca.markets`

**Real-time market data (optional)**
- Without SIP, Alpaca falls back to **IEX** (this app auto-falls back).
- Enable SIP in Alpaca for real-time consolidated quotes.

**Security**
- Never share your Secret Key.
- You can revoke/regenerate keys anytime in Alpaca.
            """
        )
        st.link_button("Open Alpaca Dashboard", url="https://app.alpaca.markets/", type="secondary")

def _is_subscribed(user_id: str) -> bool:
    """Return True if this user is marked active in Redis."""
    try:
        from common.utils.redis_cache import get_redis_client
        rc = get_redis_client()
        if not rc:
            return False
        return str(rc.get(f"user:{user_id}:active")).lower() == "true"
    except Exception:
        return False

def show_alpaca_setup(user_id):
    """Show Alpaca API credentials setup (Paper + Live)."""
    st.markdown('<div class="main-header"><h1>Setup Alpaca API</h1><p>Configure your trading credentials</p></div>', unsafe_allow_html=True)

    stored = load_alpaca_credentials(user_id)
    default_api_key_paper = stored.get("api_key_paper", "")
    default_secret_key_paper = stored.get("secret_key_paper", "")
    default_api_key_live = stored.get("api_key_live", "")
    default_secret_key_live = stored.get("secret_key_live", "")

    with st.form(key="alpaca_setup_form"):
        st.subheader("Alpaca API Configuration")

        with st.expander("Paper Trading Credentials", expanded=True):
            api_key_paper = st.text_input("Paper API Key", value=default_api_key_paper, type="password", key="alpaca_api_key_paper")
            secret_key_paper = st.text_input("Paper Secret Key", value=default_secret_key_paper, type="password", key="alpaca_secret_key_paper")

        with st.expander("Live Trading Credentials", expanded=False):
            api_key_live = st.text_input("Live API Key", value=default_api_key_live, type="password", key="alpaca_api_key_live")
            secret_key_live = st.text_input("Live Secret Key", value=default_secret_key_live, type="password", key="alpaca_secret_key_live")

        # Which env should we test immediately after save?
        test_env = st.radio(
            "Test connection for",
            ["Paper Trading", "Live Trading"],
            index=0,
            key="alpaca_test_env"
        )

        submitted = st.form_submit_button("Save & Test Connection")

        if submitted:
            # At least one side must be provided (either paper or live)
            if not (api_key_paper and secret_key_paper) and not (api_key_live and secret_key_live):
                st.error("Please provide at least Paper or Live credentials.")
                return

            # Save (only overwrites what user provided)
            if not save_alpaca_credentials(
                user_id,
                api_key_paper=api_key_paper if api_key_paper else None,
                secret_key_paper=secret_key_paper if secret_key_paper else None,
                api_key_live=api_key_live if api_key_live else None,
                secret_key_live=secret_key_live if secret_key_live else None
            ):
                st.error("Failed to save credentials")
                return

            # Test the chosen environment and connect
            with st.spinner("Testing connection..."):
                ok = initialize_alpaca_for_mode(user_id, test_env)
                if ok:
                    st.success(f"{test_env} connected!")
                    st.toast("Welcome to your trading dashboard!")
                    st.rerun()
                else:
                    st.error(f"Failed to connect to {test_env}. Please verify those credentials.")

# ---------- Equity loader (works with hash/list/zset/json) ----------
def _load_equity_timeseries(uid: str):
    import json, math
    from datetime import datetime, timezone
    import pandas as pd
    try:
        from common.utils.redis_cache import get_redis_client
    except Exception:
        return pd.DataFrame(columns=["t","equity"])

    rc = get_redis_client()
    if not rc:
        return pd.DataFrame(columns=["t","equity"])

    def _b(x):
        if isinstance(x, (bytes, bytearray)):
            try: return x.decode()
            except Exception: return str(x)
        return x

    rows = []

    # 1) JSON blob candidates
    for k in (f"user:{uid}:equity_timeseries", f"user:{uid}:equity_ts"):
        try:
            raw = rc.get(k)
            if raw:
                arr = json.loads(_b(raw))
                # expect iterable of {"t": "...", "equity": ...} OR [ [ts, val], ... ]
                for item in arr:
                    if isinstance(item, dict):
                        t = item.get("t") or item.get("time")
                        v = item.get("equity") or item.get("v") or item.get("value")
                    else:
                        t, v = item[0], item[1]
                    rows.append((_b(t), float(v)))
        except Exception:
            pass

    # BEGIN PATCH: Load equity_curve list (worker telemetry) + legacy equity_snapshots
    # 2) List of JSON lines
    if not rows:
        try:
            # Preferred key written by common.utils.telemetry.push_equity_snapshot()
            items = []
            for lkey in (f"user:{uid}:equity_curve", f"user:{uid}:equity_snapshots"):
                try:
                    items = rc.lrange(lkey, 0, -1) or []
                except Exception:
                    items = []
                if items:
                    break

            for it in items:
                try:
                    obj = json.loads(_b(it))
                    # support ts/t/time
                    t = obj.get("t") or obj.get("time") or obj.get("ts")
                    v = obj.get("equity") or obj.get("v") or obj.get("value")
                    if t is None or v is None:
                        continue
                    rows.append((_b(t), float(v)))
                except Exception:
                    pass
        except Exception:
            pass
# END PATCH

    # 3) Hash: timestamp -> equity
    if not rows:
        try:
            h = rc.hgetall(f"user:{uid}:equity") or {}
            for k, v in h.items():
                rows.append((_b(k), float(_b(v))))
        except Exception:
            pass

    # 4) Sorted set: score = epoch, member = equity or JSON
    if not rows:
        try:
            zkey = f"user:{uid}:equity"
            z = rc.zrange(zkey, 0, -1, withscores=True) or []
            for member, score in z:
                # member might be a float string or JSON
                m = _b(member)
                try:
                    v = float(m)
                except Exception:
                    try:
                        v = float(json.loads(m).get("equity"))
                    except Exception:
                        continue
                # score is epoch seconds
                ts = datetime.fromtimestamp(score, tz=timezone.utc).isoformat()
                rows.append((ts, v))
        except Exception:
            pass

    if not rows:
        return pd.DataFrame(columns=["t","equity"])

    # Normalize
    df = pd.DataFrame(rows, columns=["t","equity"]).dropna()
    # parse timestamps (accept iso or epoch string)
    def _parse_any(t):
        try:
            if isinstance(t, (int, float)) or (isinstance(t, str) and t.isdigit()):
                return datetime.fromtimestamp(float(t), tz=timezone.utc)
            return pd.to_datetime(t, utc=True)
        except Exception:
            return pd.NaT
    df["t"] = df["t"].map(_parse_any)
    df = df.dropna(subset=["t"]).sort_values("t")
    # de-dupe by minute
    df = df.drop_duplicates(subset=["t"])
    # sanity: drop non-finite
    df = df[pd.to_numeric(df["equity"], errors="coerce").map(lambda x: (x is not None) and math.isfinite(float(x)))]
    return df

# =========================
# Dashboard helpers (add once in app.py)
# =========================
import streamlit as st

def _alpaca_healthcheck(api) -> bool:
    try:
        if not api:
            return False
        from common import api_manager
        _ = api_manager.safe_api_call(api.get_account)
        return _ is not None
    except Exception:
        return False

def _ensure_alpaca_client_for_page(user_id: str) -> bool:
    """
    Ensure st.session_state['alpaca_api'] is hydrated from common.api_manager
    or by reinitializing using the persisted paper/live mode in Redis.
    """
    try:
        if st.session_state.get("alpaca_api"):
            return True

        from common import api_manager
        if getattr(api_manager, "api", None):
            st.session_state["alpaca_api"] = api_manager.api
            return True

        # Re-init based on saved mode in Redis
        try:
            from common.utils.redis_cache import get_redis_client
            import json as _json
            rc = get_redis_client()
            mode_raw = rc.get(f"user:{user_id}:mode") or "{}"
            scope = "paper" if (_json.loads(mode_raw).get("paper", True)) else "live"
        except Exception:
            scope = "paper"

        api_manager.reinitialize_api(scope=scope)
        if getattr(api_manager, "api", None):
            st.session_state["alpaca_api"] = api_manager.api
            return True
    except Exception:
        pass
    return False

def _normalize_trade_logs(df):
    import pandas as pd
    rename = {
        "Ticker": "Symbol", "symbol": "Symbol",
        "Action": "Side", "side": "Side",
        "Timestamp": "Time", "time": "Time",
        "PnL%": "PnL %", "pnl_pct": "PnL %"
    }
    df = df.rename(columns=rename)
    if "Time" in df.columns:
        try:
            df["Time"] = pd.to_datetime(df["Time"], utc=True, errors="coerce")
        except Exception:
            pass
    return df

def _load_trades_df(uid: str | None = None):
    """
    Best-effort trade log loader that always returns a DataFrame (possibly empty).
    Lives in app.py to end signature mismatches elsewhere.
    """
    import pandas as pd
    try:
        if uid is None:
            from common.config import config as _cfg
            uid = getattr(_cfg, "USER_ID", None) or st.session_state.get("user_id") or "default"
    except Exception:
        uid = st.session_state.get("user_id") or "default"

    # Try a canonical telemetry path first
    try:
        from common.utils.telemetry import fetch_trade_logs
        rows = fetch_trade_logs(uid) or []
        if not rows:
            return pd.DataFrame()
        return _normalize_trade_logs(pd.DataFrame(rows))
    except Exception:
        pass

    # Fallbacks (keep it empty if nothing else is wired)
    try:
        from common.utils.telemetry import get_trade_logs
        df = get_trade_logs(uid) or []
        return _normalize_trade_logs(pd.DataFrame(df))
    except Exception:
        return pd.DataFrame()

# Streamlit width compatibility: prefer width="stretch" if supported; fallback to use_container_width=True
# Removed duplicate _df definition during V2 cleanup.

# Removed duplicate _line definition during V2 cleanup.

def show_dashboard_page(user_id: str):
    """Render the live auto-trading command center without changing trading logic."""
    import html
    import json
    import pandas as pd
    from datetime import datetime, date, timedelta

    try:
        from common.utils.redis_cache import get_redis_client
        rc = get_redis_client()
    except Exception:
        rc = None

    def _b(value):
        if value is None:
            return ""
        if isinstance(value, (bytes, bytearray)):
            try:
                return value.decode("utf-8", "ignore").strip()
            except Exception:
                return str(value).strip()
        return str(value).strip()

    def _truthy(value) -> bool:
        return _b(value).lower() in ("1", "true", "yes", "on")

    def _safe_float(value, default=0.0):
        try:
            return float(value or 0)
        except Exception:
            return float(default)

    def _section_header(title: str, subtitle: str = ""):
        st.markdown(
            f"<div class='smk-section-label'>{html.escape(title)}</div>"
            f"<div class='smk-section-subtitle'>{html.escape(subtitle)}</div>",
            unsafe_allow_html=True,
        )

    def _symbol_values(df):
        if not isinstance(df, pd.DataFrame) or df.empty:
            return []
        symbol_col = next(
            (c for c in ("Symbol", "symbol", "Ticker", "ticker") if c in df.columns),
            df.columns[0] if len(df.columns) else None,
        )
        if symbol_col is None:
            return []
        values = []
        seen = set()
        for raw in df[symbol_col].tolist():
            symbol = str(raw or "").strip().upper()
            if symbol and symbol not in seen:
                seen.add(symbol)
                values.append(symbol)
        return values

    from common import api_manager
    api = st.session_state.get("alpaca_api") or getattr(api_manager, "api", None)
    if not _alpaca_healthcheck(api):
        if _ensure_alpaca_client_for_page(user_id):
            api = st.session_state.get("alpaca_api") or getattr(api_manager, "api", None)
    if not _alpaca_healthcheck(api):
        _show_alpaca_missing_banner(user_id)
        return

    try:
        from common.config import config as _cfg
        uid = getattr(_cfg, "USER_ID", None) or st.session_state.get("user_id") or user_id or "default"
        feed_name = str(getattr(_cfg, "ALPACA_FEED", "iex") or "iex").upper()
        configured_paper = bool(getattr(_cfg, "PAPER_TRADING_MODE", True))
    except Exception:
        uid = st.session_state.get("user_id") or user_id or "default"
        feed_name = "IEX"
        configured_paper = True

    # Account snapshot
    acct = None
    equity = cash = buying_power = portfolio_value = last_equity = 0.0
    try:
        acct = api_manager.safe_api_call(api.get_account) if api else None
        if acct:
            equity = _safe_float(getattr(acct, "equity", 0))
            cash = _safe_float(getattr(acct, "cash", 0))
            buying_power = _safe_float(getattr(acct, "buying_power", 0))
            portfolio_value = _safe_float(getattr(acct, "portfolio_value", equity), equity)
            last_equity = _safe_float(getattr(acct, "last_equity", equity), equity)
    except Exception:
        acct = None

    day_pnl = equity - last_equity if last_equity else 0.0
    day_pnl_pct = (day_pnl / last_equity * 100) if last_equity else 0.0

    # Runtime controls/status
    try:
        current_paused = _truthy(rc.get(f"user:{user_id}:bot_pause")) if rc else False
    except Exception:
        current_paused = False

    try:
        worker_hb = _b(rc.get(f"user:{user_id}:worker_hb")) if rc else ""
    except Exception:
        worker_hb = ""

    try:
        regime = _b(rc.get(f"user:{uid}:market_regime")) if rc else ""
    except Exception:
        regime = ""
    regime = regime.capitalize() or "Unknown"

    # Load all existing dashboard data through the original providers.
    with st.spinner("Syncing account, worker and market data..."):
        equity_df = _load_equity_timeseries(uid) if "_load_equity_timeseries" in globals() else pd.DataFrame()

        try:
            watchlist_df = _load_watchlist_df(uid)
        except TypeError:
            try:
                watchlist_df = _load_watchlist_df()
            except Exception:
                watchlist_df = pd.DataFrame()
        except Exception:
            watchlist_df = pd.DataFrame()

        try:
            open_positions = _load_open_positions_df(uid)
        except TypeError:
            try:
                open_positions = _load_open_positions_df()
            except Exception:
                open_positions = pd.DataFrame()
        except Exception:
            open_positions = pd.DataFrame()

        try:
            trade_logs = _load_trades_df(uid)
        except Exception:
            trade_logs = pd.DataFrame()

        try:
            from common.utils.telemetry import fetch_decision_logs
            decision_logs = fetch_decision_logs(uid, limit=250)
        except Exception:
            decision_logs = []

    # Normalize the trade log once, but keep graceful fallbacks for legacy schemas.
    if isinstance(trade_logs, pd.DataFrame) and not trade_logs.empty:
        try:
            trade_logs = _normalize_trade_logs(trade_logs)
        except Exception:
            trade_logs = trade_logs.copy()

    latest_equity = (
        _safe_float(equity_df["equity"].iloc[-1], equity)
        if isinstance(equity_df, pd.DataFrame)
        and not equity_df.empty
        and "equity" in equity_df.columns
        else equity
    )

    num_positions = (
        0
        if not isinstance(open_positions, pd.DataFrame) or open_positions.empty
        else len(open_positions)
    )

    num_trades_today = 0
    if isinstance(trade_logs, pd.DataFrame) and not trade_logs.empty:
        time_col = next(
            (c for c in ("Time", "timestamp", "Timestamp", "time") if c in trade_logs.columns),
            None,
        )
        if time_col:
            try:
                times = pd.to_datetime(trade_logs[time_col], utc=True, errors="coerce")
                eastern_today = pd.Timestamp.now(tz="America/New_York").date()
                num_trades_today = int((times.dt.tz_convert("America/New_York").dt.date == eastern_today).sum())
            except Exception:
                num_trades_today = 0

    monitored_symbols = _symbol_values(watchlist_df)
    trading_running = not current_paused
    worker_online = bool(worker_hb)
    mode_label = st.session_state.get("trading_mode") or ("Paper Trading" if configured_paper else "Live Trading")

    try:
        raw_execution_mode = (
            _b(rc.hget(f"user:{uid}:settings", "execution_mode"))
            or _b(rc.hget(f"user:{uid}:settings", "EXECUTION_MODE"))
            if rc else ""
        )
    except Exception:
        raw_execution_mode = ""
    try:
        config_execution_mode = str(getattr(_cfg, "EXECUTION_MODE", "shadow") or "shadow")
    except Exception:
        config_execution_mode = "shadow"
    execution_mode = (raw_execution_mode or config_execution_mode).strip().lower()
    if execution_mode not in ("shadow", "paper", "live"):
        execution_mode = "shadow"

    execution_labels = {
        "shadow": "Shadow monitoring",
        "paper": "Paper execution",
        "live": "Live execution",
    }
    execution_label = execution_labels[execution_mode]

    if current_paused:
        page_status, page_status_class = "Paused", "warn"
    elif execution_mode == "shadow":
        page_status, page_status_class = "Monitoring", "good"
    elif execution_mode == "paper":
        page_status, page_status_class = "Paper armed", "warn"
    else:
        page_status, page_status_class = "Live armed", "bad"

    worker_status = "Worker online" if worker_online else "No worker heartbeat"
    worker_status_class = "good" if worker_online else "bad"

    st.markdown(
        f"""
        <div class="smk-page-header">
          <div>
            <div class="smk-page-eyebrow">Decision-Gated Trading</div>
            <div class="smk-page-title">Trading Command Center</div>
            <div class="smk-page-subtitle">Transparent setup scoring, validated model gates, account health and broker activity.</div>
          </div>
          <div class="smk-status-stack">
            <span class="smk-chip {page_status_class}">{page_status}</span>
            <span class="smk-chip {worker_status_class}">{worker_status}</span>
            <span class="smk-chip">{html.escape(execution_label)}</span>
            <span class="smk-chip">{html.escape(str(mode_label))}</span>
            <span class="smk-chip">{html.escape(feed_name)} feed</span>
          </div>
        </div>
        """,
        unsafe_allow_html=True,
    )

    # KPI row
    m1, m2, m3, m4, m5 = st.columns(5)
    with m1:
        st.metric("Account Equity", f"${latest_equity:,.2f}")
    with m2:
        st.metric("Buying Power", f"${buying_power:,.2f}")
    with m3:
        st.metric(
            "Day P/L",
            f"${day_pnl:,.2f}",
            delta=f"{day_pnl_pct:+.2f}%",
            delta_color="normal",
        )
    with m4:
        st.metric("Open Positions", f"{num_positions:,}", delta=f"{num_trades_today} trades today")
    with m5:
        st.metric("Market Regime", regime)

    st.write("")

    # Main command-center grid
    left_col, center_col, right_col = st.columns([1.02, 2.18, 1.18], gap="medium")

    with left_col:
        with st.container(border=True):
            _section_header("Monitored Symbols", "The active universe currently feeding the trader.")

            if monitored_symbols:
                rows = []
                for symbol in monitored_symbols[:12]:
                    rows.append(
                        "<div class='smk-symbol-row'>"
                        f"<div><div class='smk-symbol-name'>{html.escape(symbol)}</div>"
                        "<div class='smk-symbol-tag'>Monitored</div></div>"
                        "<span class='smk-symbol-dot'></span>"
                        "</div>"
                    )
                st.markdown("<div class='smk-symbol-list'>" + "".join(rows) + "</div>", unsafe_allow_html=True)
                if len(monitored_symbols) > 12:
                    st.caption(f"Showing 12 of {len(monitored_symbols)} symbols")
            elif isinstance(watchlist_df, pd.DataFrame) and not watchlist_df.empty:
                _df(watchlist_df, height=365)
            else:
                st.info("No monitored symbols are available.")

            if st.button("Manage monitored symbols", key=f"dashboard_manage_symbols_{uid}", use_container_width=True):
                st.session_state["nav_override"] = "Settings"
                st.rerun()

        with st.container(border=True):
            _section_header("Account Snapshot", "Current broker-side balances.")
            st.markdown(
                f"""
                <div class="smk-status-card">
                  <div class="smk-status-card-row"><span>Cash</span><strong>${cash:,.2f}</strong></div>
                  <div class="smk-status-card-row"><span>Portfolio value</span><strong>${portfolio_value:,.2f}</strong></div>
                  <div class="smk-status-card-row"><span>Data feed</span><strong>{html.escape(feed_name)}</strong></div>
                  <div class="smk-status-card-row"><span>Broker account</span><strong>{html.escape(str(mode_label))}</strong></div>
                  <div class="smk-status-card-row"><span>Execution</span><strong>{html.escape(execution_label)}</strong></div>
                </div>
                """,
                unsafe_allow_html=True,
            )

    with center_col:
        with st.container(border=True):
            header_col, range_col = st.columns([2.4, 1])
            with header_col:
                _section_header("Equity Curve", "Account equity captured by the worker over time.")
            with range_col:
                range_sel = st.selectbox(
                    "Range",
                    ["1W", "1M", "3M", "All"],
                    index=1,
                    key=f"command_eq_range_{uid}",
                    label_visibility="collapsed",
                )

            chart_df = pd.DataFrame()
            if isinstance(equity_df, pd.DataFrame) and not equity_df.empty and {"t", "equity"}.issubset(equity_df.columns):
                chart_df = equity_df.copy()
                try:
                    chart_df["t"] = pd.to_datetime(chart_df["t"], utc=True, errors="coerce")
                    days_map = {"1W": 7, "1M": 30, "3M": 90}
                    if range_sel in days_map:
                        cutoff = pd.Timestamp.now(tz="UTC") - pd.Timedelta(days=days_map[range_sel])
                        filtered = chart_df.loc[chart_df["t"] >= cutoff].copy()
                        if not filtered.empty:
                            chart_df = filtered
                except Exception:
                    pass

            if not chart_df.empty:
                chart_view = chart_df.rename(columns={"t": "Date", "equity": "Equity ($)"}).set_index("Date")
                st.line_chart(chart_view["Equity ($)"], width="stretch", height=315)
                st.caption(f"{len(chart_view):,} snapshots · Latest ${latest_equity:,.2f}")
            elif latest_equity > 0:
                fallback = pd.DataFrame(
                    {"Equity ($)": [latest_equity]},
                    index=[pd.Timestamp.now(tz="UTC")],
                )
                st.line_chart(fallback, width="stretch", height=315)
                st.caption("Live account fallback. Worker snapshots will build the history.")
            else:
                st.info("No equity history is available yet.")

        with st.container(border=True):
            _section_header("Open Positions", "Actual open Alpaca positions, not scanner candidates.")
            if isinstance(open_positions, pd.DataFrame) and not open_positions.empty:
                _df(open_positions, hide_index=True, height=310)
            else:
                st.info("No open positions.")

    with right_col:
        with st.container(border=True):
            _section_header("Engine Control", "Pause signal processing and new entries without disconnecting the dashboard.")

            try:
                new_paused = st.toggle(
                    "Pause decision engine",
                    value=current_paused,
                    key=f"dashboard_pause_worker_{uid}",
                    help="When enabled, the worker should not approve or place new entries.",
                )
                if rc and new_paused != current_paused:
                    rc.set(f"user:{user_id}:bot_pause", "true" if new_paused else "false")
                    rc.set(f"user:{user_id}:bot_pause_updated_at", datetime.utcnow().isoformat())
                    st.success("Trading pause state updated.")
            except Exception as exc:
                new_paused = current_paused
                st.warning(f"Could not update pause state: {exc}")

            if new_paused:
                effective_status, effective_class = "Paused", "warn"
            elif execution_mode == "shadow":
                effective_status, effective_class = "Monitoring only", "good"
            elif execution_mode == "paper":
                effective_status, effective_class = "Paper orders enabled", "warn"
            else:
                effective_status, effective_class = "Live orders requested", "bad"
            st.markdown(
                f"""
                <div class="smk-status-card">
                  <div class="smk-status-card-row"><span>Engine</span><strong class="{effective_class}">{effective_status}</strong></div>
                  <div class="smk-status-card-row"><span>Worker</span><strong>{'Online' if worker_online else 'No heartbeat'}</strong></div>
                  <div class="smk-status-card-row"><span>Market regime</span><strong>{html.escape(regime)}</strong></div>
                  <div class="smk-status-card-row"><span>Broker trades today</span><strong>{num_trades_today}</strong></div>
                </div>
                """,
                unsafe_allow_html=True,
            )

        with st.container(border=True):
            _section_header("Decision Feed", "Approved and rejected setup decisions from the worker.")
            if decision_logs:
                decision_rows = []
                for rec in decision_logs[:10]:
                    status = str(rec.get("status") or "unknown").replace("_", " ").title()
                    reasons = rec.get("reasons") or []
                    reason = str(reasons[0]) if reasons else ""
                    setup_score = rec.get("setup_score")
                    model_probability = rec.get("model_probability")
                    ts = str(rec.get("ts") or "")
                    try:
                        ts_value = pd.to_datetime(ts, utc=True, errors="coerce")
                        if pd.notna(ts_value):
                            ts = ts_value.tz_convert("America/New_York").strftime("%m/%d %I:%M %p")
                    except Exception:
                        pass
                    decision_rows.append({
                        "Time (ET)": ts,
                        "Symbol": str(rec.get("symbol") or ""),
                        "Decision": status,
                        "Setup": (f"{float(setup_score):.0f}" if setup_score is not None else "—"),
                        "Model": (f"{float(model_probability):.1%}" if model_probability is not None else "—"),
                        "Reason": reason,
                    })
                _df(pd.DataFrame(decision_rows), hide_index=True, height=340)
            else:
                st.info("No decision records yet. Start the worker in Shadow mode to build an audit trail.")

            if st.button("Open model validation", key=f"dashboard_model_validation_{uid}", use_container_width=True):
                st.session_state["nav_override"] = "Model Stats"
                st.rerun()

    st.write("")

    # Full portfolio/activity detail remains available without crowding the live view.
    positions_tab, trades_tab, diagnostics_tab = st.tabs(["Portfolio Detail", "Trade History", "System Detail"])

    with positions_tab:
        if isinstance(open_positions, pd.DataFrame) and not open_positions.empty:
            _df(open_positions, hide_index=True)
            if "Sector" in open_positions.columns and open_positions["Sector"].notna().any():
                with st.expander("Sector exposure", expanded=False):
                    sector_counts = open_positions["Sector"].replace({"": None}).dropna().value_counts()
                    if not sector_counts.empty:
                        st.bar_chart(sector_counts)
        else:
            st.info("No open positions.")

    with trades_tab:
        if isinstance(trade_logs, pd.DataFrame) and not trade_logs.empty:
            filtered_df = trade_logs.copy()
            time_col = next(
                (c for c in ("Time", "timestamp", "Timestamp", "time") if c in filtered_df.columns),
                None,
            )
            if time_col:
                try:
                    parsed = pd.to_datetime(filtered_df[time_col], utc=True, errors="coerce")
                    valid = parsed.dropna()
                    if not valid.empty:
                        eastern = valid.dt.tz_convert("America/New_York")
                        min_day, max_day = eastern.min().date(), eastern.max().date()
                        default_start = max(min_day, max_day - timedelta(days=7))
                        selected_dates = st.date_input(
                            "Trade dates (ET)",
                            value=(default_start, max_day),
                            min_value=min_day,
                            max_value=max_day,
                            key=f"command_trade_dates_{uid}",
                        )
                        if isinstance(selected_dates, tuple) and len(selected_dates) == 2:
                            start_day, end_day = selected_dates
                        else:
                            start_day = end_day = selected_dates
                        all_eastern = parsed.dt.tz_convert("America/New_York")
                        mask = (all_eastern.dt.date >= start_day) & (all_eastern.dt.date <= end_day)
                        filtered_df = filtered_df.loc[mask].copy()
                except Exception:
                    pass

            _df(filtered_df, hide_index=True)
            try:
                csv_bytes = filtered_df.to_csv(index=False).encode("utf-8")
                st.download_button(
                    "Download trade history",
                    data=csv_bytes,
                    file_name=f"trades_{datetime.utcnow().strftime('%Y%m%d')}.csv",
                    mime="text/csv",
                    key=f"command_download_trades_{uid}",
                    use_container_width=True,
                )
            except Exception:
                st.caption("Trade export is unavailable.")
        else:
            st.info("No trade history is available.")

    with diagnostics_tab:
        diagnostic_rows = pd.DataFrame(
            [
                {"Component": "Alpaca account", "Status": "Connected" if acct else "Unavailable"},
                {"Component": "Background worker", "Status": "Online" if worker_online else "No heartbeat"},
                {"Component": "Trading engine", "Status": "Paused" if current_paused else "Running"},
                {"Component": "Market data feed", "Status": feed_name},
                {"Component": "Redis", "Status": "Connected" if rc else "Unavailable"},
            ]
        )
        _df(diagnostic_rows, hide_index=True)

        
def render_alpaca_credentials_section(user_id: str, show_header: bool = True):
    import json
    from common.utils.redis_cache import get_redis_client

    if show_header:
        st.subheader("Alpaca API Credentials")

    rc = get_redis_client()
    if not rc:
        st.error("Redis unavailable; cannot save credentials.")
        return

    # Which mode are we in? (paper/live) – the worker reads this too
    mode_raw = rc.get(f"user:{user_id}:mode") or "{}"
    try:
        mode_json = json.loads(mode_raw)
    except Exception:
        mode_json = {}
    is_paper = bool(mode_json.get("paper", True))  # default to paper

    k = f"user:{user_id}:alpaca"
    existing = rc.hgetall(k) or {}

    with st.form("alpaca_creds_form"):
        if is_paper:
            ak = st.text_input("Paper API Key", value=existing.get("paper_api_key", ""), type="password")
            sk = st.text_input("Paper Secret Key", value=existing.get("paper_secret_key", ""), type="password")
            bu = st.text_input("Paper Base URL", value=existing.get("paper_base_url", "https://paper-api.alpaca.markets"))
            submit = st.form_submit_button("Save Paper Credentials")
            if submit:
                rc.hset(k, mapping={
                    "paper_api_key": ak.strip(),
                    "paper_secret_key": sk.strip(),
                    "paper_base_url": bu.strip(),
                })
                st.success("Saved paper credentials.")
        else:
            ak = st.text_input("Live API Key", value=existing.get("live_api_key", ""), type="password")
            sk = st.text_input("Live Secret Key", value=existing.get("live_secret_key", ""), type="password")
            bu = st.text_input("Live Base URL", value=existing.get("live_base_url", "https://api.alpaca.markets"))
            submit = st.form_submit_button("Save Live Credentials")
            if submit:
                rc.hset(k, mapping={
                    "live_api_key": ak.strip(),
                    "live_secret_key": sk.strip(),
                    "live_base_url": bu.strip(),
                })
                st.success("Saved live credentials.")

    st.caption("Stored per-user in Redis. The worker picks paper/live from **Trading Mode** in Settings.")

def show_model_stats_page(user_id):
    """Render only observed model and decision metrics; never display placeholder performance."""
    import json
    import pandas as pd

    st.markdown(
        '<div class="main-header"><h1>Model Validation</h1>'
        '<p>Observed holdout metrics, signal decisions and rejection reasons</p></div>',
        unsafe_allow_html=True,
    )

    try:
        from common.utils.telemetry import (
            fetch_decision_logs,
            fetch_pending_signal_outcomes,
            fetch_signal_outcomes,
        )
        decisions = fetch_decision_logs(user_id, limit=1000)
        signal_outcomes = fetch_signal_outcomes(user_id, limit=3000)
        pending_outcomes = fetch_pending_signal_outcomes(user_id, limit=1000)
    except Exception:
        decisions = []
        signal_outcomes = []
        pending_outcomes = []

    st.info(
        "Model probability is a validation gate, not a promise of profit. "
        "A ticker is eligible only when its model is trained on enough observations and "
        "passes chronological holdout checks. Conservative heuristic estimates cannot approve orders."
    )

    approved_statuses = {"shadow_approved", "order_submitted"}
    approved_count = sum(1 for row in decisions if str(row.get("status")) in approved_statuses)
    submitted_count = sum(1 for row in decisions if str(row.get("status")) == "order_submitted")
    rejected_count = sum(1 for row in decisions if not bool(row.get("approved")))

    latest_models = {}
    probabilities = []
    for row in decisions:
        symbol = str(row.get("symbol") or "").upper()
        probability = row.get("model_probability")
        try:
            if probability is not None:
                probabilities.append(float(probability))
        except Exception:
            pass

        metrics = row.get("metrics") or {}
        if isinstance(metrics, str):
            try:
                metrics = json.loads(metrics)
            except Exception:
                metrics = {}
        model_info = metrics.get("model") if isinstance(metrics, dict) else None
        if symbol and isinstance(model_info, dict) and symbol not in latest_models:
            latest_models[symbol] = {
                **model_info,
                "last_probability": probability,
                "last_decision": row.get("status"),
                "last_seen": row.get("ts"),
            }

    validated_count = sum(1 for row in latest_models.values() if bool(row.get("ready")))

    c1, c2, c3, c4 = st.columns(4)
    with c1:
        st.metric("Decisions Logged", f"{len(decisions):,}")
    with c2:
        st.metric("Approved Signals", f"{approved_count:,}")
    with c3:
        st.metric("Broker Orders", f"{submitted_count:,}")
    with c4:
        st.metric("Validated Ticker Models", f"{validated_count:,}")

    resolved_outcomes = [
        row for row in signal_outcomes
        if str(row.get("status") or "").lower() == "resolved"
    ]
    expired_outcomes = [
        row for row in signal_outcomes
        if str(row.get("status") or "").lower() == "expired"
    ]

    st.subheader("Shadow Signal Validation")
    if resolved_outcomes:
        final_returns = pd.Series(
            [pd.to_numeric(row.get("final_return_pct"), errors="coerce") for row in resolved_outcomes],
            dtype="float64",
        ).dropna()
        mfe_values = pd.Series(
            [pd.to_numeric(row.get("mfe_pct"), errors="coerce") for row in resolved_outcomes],
            dtype="float64",
        ).dropna()
        mae_values = pd.Series(
            [pd.to_numeric(row.get("mae_pct"), errors="coerce") for row in resolved_outcomes],
            dtype="float64",
        ).dropna()
        positive_rate = float((final_returns > 0).mean()) if not final_returns.empty else 0.0

        o1, o2, o3, o4, o5 = st.columns(5)
        with o1:
            st.metric("Completed Checkpoints", f"{len(resolved_outcomes):,}")
        with o2:
            st.metric("Positive at Checkpoint", f"{positive_rate:.1%}")
        with o3:
            st.metric("Average Final Return", f"{final_returns.mean():+.2f}%" if not final_returns.empty else "—")
        with o4:
            st.metric("Average MFE", f"{mfe_values.mean():+.2f}%" if not mfe_values.empty else "—")
        with o5:
            st.metric("Average MAE", f"{mae_values.mean():+.2f}%" if not mae_values.empty else "—")

        outcome_df = pd.DataFrame(resolved_outcomes)
        for column in ("horizon_minutes", "final_return_pct", "mfe_pct", "mae_pct"):
            if column in outcome_df.columns:
                outcome_df[column] = pd.to_numeric(outcome_df[column], errors="coerce")
        if "horizon_minutes" in outcome_df.columns:
            summary_rows = []
            for horizon, group in outcome_df.dropna(subset=["horizon_minutes"]).groupby("horizon_minutes"):
                returns = group["final_return_pct"].dropna()
                summary_rows.append({
                    "Horizon": f"{int(horizon)} min",
                    "Checkpoints": int(len(group)),
                    "Positive Rate": f"{float((returns > 0).mean()):.1%}" if not returns.empty else "—",
                    "Average Final": f"{returns.mean():+.3f}%" if not returns.empty else "—",
                    "Median Final": f"{returns.median():+.3f}%" if not returns.empty else "—",
                    "Average MFE": f"{group['mfe_pct'].dropna().mean():+.3f}%" if group['mfe_pct'].notna().any() else "—",
                    "Average MAE": f"{group['mae_pct'].dropna().mean():+.3f}%" if group['mae_pct'].notna().any() else "—",
                })
            if summary_rows:
                st.dataframe(pd.DataFrame(summary_rows), hide_index=True, width="stretch")

        recent_outcome_rows = []
        for row in resolved_outcomes[:100]:
            recent_outcome_rows.append({
                "Signal Time": str(row.get("signal_ts") or ""),
                "Symbol": str(row.get("symbol") or ""),
                "Horizon": f"{int(row.get('horizon_minutes') or 0)} min",
                "Entry": row.get("entry_price"),
                "Final Return": f"{float(row.get('final_return_pct') or 0):+.3f}%",
                "MFE": f"{float(row.get('mfe_pct') or 0):+.3f}%",
                "MAE": f"{float(row.get('mae_pct') or 0):+.3f}%",
                "Setup": row.get("setup_score"),
                "Model": row.get("model_probability"),
            })
        with st.expander("Recent shadow checkpoints", expanded=False):
            st.dataframe(pd.DataFrame(recent_outcome_rows), hide_index=True, width="stretch", height=360)
    else:
        st.info(
            "No completed shadow checkpoints yet. Approved Shadow-mode signals are tracked at "
            "15, 30 and 60 minutes when enough same-session market time remains."
        )

    st.caption(
        f"Pending checkpoints: {len(pending_outcomes):,} · Expired/unresolved checkpoints: {len(expired_outcomes):,}. "
        "These are raw long-signal market outcomes, not simulated fills. They exclude spread, slippage, "
        "latency, fees and order execution effects."
    )

    if not decisions:
        st.warning(
            "No decision audit trail exists yet. Run the worker in Shadow mode during market hours. "
            "The engine will record accepted and rejected setups without sending orders."
        )
        return

    st.subheader("Latest Ticker Model Status")
    if latest_models:
        model_rows = []
        for symbol, info in latest_models.items():
            model_rows.append({
                "Symbol": symbol,
                "Ready": "Yes" if bool(info.get("ready")) else "No",
                "Backend": str(info.get("backend") or "untrained"),
                "Last Probability": (
                    f"{float(info.get('last_probability')):.1%}"
                    if info.get("last_probability") is not None else "—"
                ),
                "Balanced Accuracy": f"{float(info.get('balanced_accuracy') or 0):.3f}",
                "Precision": f"{float(info.get('precision') or 0):.3f}",
                "Recall": f"{float(info.get('recall') or 0):.3f}",
                "Brier": f"{float(info.get('brier') or 1):.3f}",
                "Quality Weight": f"{float(info.get('quality_weight') or 0):.3f}",
                "Test Samples": int(info.get("test_samples") or 0),
                "Reason": str(info.get("reason") or ""),
            })
        model_df = pd.DataFrame(model_rows).sort_values(
            ["Ready", "Quality Weight", "Symbol"], ascending=[False, False, True]
        )
        st.dataframe(model_df, hide_index=True, width="stretch", height=360)
    else:
        st.warning(
            "The worker has not logged model metadata yet. Any probabilities currently shown should be "
            "treated as unvalidated monitoring output."
        )

    left, right = st.columns(2)
    with left:
        st.subheader("Decision Outcomes")
        status_counts = {}
        for row in decisions:
            status = str(row.get("status") or "unknown").replace("_", " ").title()
            status_counts[status] = status_counts.get(status, 0) + 1
        status_df = pd.DataFrame(
            [{"Decision": key, "Count": value} for key, value in status_counts.items()]
        ).sort_values("Count", ascending=False)
        st.bar_chart(status_df.set_index("Decision")["Count"])

    with right:
        st.subheader("Model Probability Distribution")
        if probabilities:
            bins = [0.0, 0.50, 0.55, 0.60, 0.65, 0.70, 0.80, 0.90, 1.01]
            labels = ["<50%", "50–55%", "55–60%", "60–65%", "65–70%", "70–80%", "80–90%", "90%+"]
            bucketed = pd.cut(pd.Series(probabilities), bins=bins, labels=labels, right=False)
            dist = bucketed.value_counts(sort=False).rename("Count").to_frame()
            st.bar_chart(dist)
        else:
            st.info("No model probabilities have been recorded.")

    st.subheader("Recent Rejection Reasons")
    rejection_rows = []
    for row in decisions:
        if bool(row.get("approved")):
            continue
        reasons = row.get("reasons") or []
        rejection_rows.append({
            "Time": str(row.get("ts") or ""),
            "Symbol": str(row.get("symbol") or ""),
            "Stage": str(row.get("status") or "unknown").replace("_", " ").title(),
            "Setup Score": row.get("setup_score"),
            "Model Probability": row.get("model_probability"),
            "Reason": str(reasons[0]) if reasons else "No reason recorded",
        })
        if len(rejection_rows) >= 100:
            break
    if rejection_rows:
        st.dataframe(pd.DataFrame(rejection_rows), hide_index=True, width="stretch", height=380)
    else:
        st.success("No rejected decisions are currently recorded.")

    st.caption(
        f"Rejected decisions: {rejected_count:,}. This page intentionally uses worker telemetry only; "
        "it does not invent or estimate model performance."
    )

# ===================== Admin Helpers: Legal / Docs / Consent =====================
import datetime, json, textwrap
from pathlib import Path

try:
    from common.utils.redis_cache import get_redis_client
except Exception:
    get_redis_client = lambda: None

LEGAL_CTX = {
    "APP_NAME": "SMKGPT Day Trader",
    "LEGAL_NAME": "Rain.AI LLC",
    "GOVERNING_LAW": "Washington, USA",
    "CONTACT_EMAIL": "ryan@smkgpt.com",
    "EFFECTIVE_DATE": "2025-11-13",
    "WEBSITE_URL": "https://app.smkgpt.com",
}

def _fill_legal(doc: str) -> str:
    out = doc
    for k, v in LEGAL_CTX.items():
        out = out.replace(f"{{{{{k}}}}}", str(v))
    return textwrap.dedent(out).strip()

TERMS_MD = """
# Terms of Service — SMKGPT

**Effective:** November 13, 2025

> This app is not financial advice and does not guarantee profits. You are responsible for your account and risk.

## 1) Who we are
SMKGPT is provided by RYAN SMITH Contact: ryan@smkgpt.com.

## 2) Not an advisor / No fiduciary duty
We are **not** an investment advisor, broker-dealer, or fiduciary. The service is for **information and tooling only**, not personalized recommendations.

## 3) Your responsibilities
- You own all trading decisions and outcomes.
- You will comply with your broker’s terms and market rules.
- You will keep API keys and credentials secure.

## 4) Subscription & billing
- Managed by Stripe. Recurring until canceled. See Stripe invoices/portal for status.

## 5) Acceptable use
No misuse, scraping, reverse engineering, or unlawful activity.

## 6) Availability & updates
We may update, pause, or discontinue features. No uptime guarantees.

## 7) Third-party services
The app integrates with **Alpaca**, **Stripe**, **Upstash/Redis**. Their terms apply.

## 8) Results & backtests
Past performance and backtests are **not** indicative of future results.

## 9) Limitation of liability
To the maximum extent allowed, our aggregate liability is limited to **fees paid in the last 3 months**.

## 10) Warranty disclaimer
Service provided **“as is.”**

## 11) Termination
We may suspend/terminate for policy violations or risk/security reasons.

## 12) Governing law & disputes
Governing law: **WASHINGTON**. Venue there exclusively.

## 13) Changes
We may update these Terms. Continued use = acceptance.

## 14) Contact
ryan@smkgpt.com
"""

PRIVACY_MD = """
# Privacy Policy — SMKGPT

**Effective:** November 13, 2025 · **Provider:** RYAN SMITH 
Contact ryan@smkgpt.com

## What we collect
- **Account:** email, subscription status, legal acceptances
- **Trading app data:** settings, watchlists, logs, model metrics you generate
- **Broker/API data:** account metadata and quotes/orders via Alpaca (you authorize)
- **Payments:** Stripe (we store Stripe IDs, not full card data)

## Why we collect
- Provide core functionality, risk controls, dashboards, and support
- Detect abuse, diagnose issues, improve models (aggregate/anonymous where possible)
- Comply with legal obligations and billing

## Retention
- App configuration/logs: while active + up to 12 months (unless deleted)
- Stripe records: per tax/accounting
- Backups: rolling window

## Sharing
- **Processors:** Stripe, Alpaca, Upstash/Redis
- **Legal:** if required by law/security

## Security
- Env-scoped secrets, HTTPS, least privilege. You must protect your keys/devices.

## Your choices
- Delete your account/config. We remove app data except required billing records.
"""

RISK_MD = """
# Risk & Earnings Disclaimer — SMKGPT

Trading securities involves **substantial risk**, including the risk of **total loss**.
No guarantee of profits or specific outcomes. Backtests are hypothetical and rely on assumptions.
Live results vary due to slippage, liquidity, fees, outages, and data errors.
"""

SECURITY_MD = """
# Security Overview — SMKGPT

## Architecture
- **Web UI:** Streamlit
- **Worker:** background trading loop
- **Storage:** Upstash/Redis (per-user namespacing)
- **Billing:** Stripe (PCI compliant)

## Practices
- Encrypted transport, least-privilege API access, error handling, limited retries
- Secrets via env vars & Redis; no card data stored by us
"""

README_MD = """
# SMKGPT

SaaS day-trading automation integrating **Alpaca** (broker), **Streamlit** (UI), **Redis/Upstash** (state), and a multi-layer **AI ensemble**.

## Features
- Dual-horizon ensemble (intraday + daily), blended probabilities
- Meta-model approval & RL-based hold/exit logic
- Dynamic watchlist (optimizer + day-mode scanners + rotating slices)
- Risk governors (position limits, cooldown, VWAP/volume/regime checks)
- EOD liquidation & equity snapshots
- Stripe billing + per-user legal acceptance gate
"""

def _save_legal_accept(user_id: str, slug: str, version: str = "") -> bool:
    rc = get_redis_client()
    if not rc:
        return False
    key = f"user:{user_id}:legal_accept"
    payload = {
        "slug": slug,
        "version": version or LEGAL_CTX["EFFECTIVE_DATE"],
        "accepted": True,
        "ts": datetime.datetime.utcnow().isoformat()
    }
    try:
        rc.hset(key, mapping={slug: json.dumps(payload)})
        return True
    except Exception:
        return False

def _get_legal_accept(user_id: str, slug: str):
    rc = get_redis_client()
    if not rc:
        return None
    try:
        raw = rc.hget(f"user:{user_id}:legal_accept", slug)
        return json.loads(raw) if raw else None
    except Exception:
        return None

def user_has_legal_consent(user_id: str) -> bool:
    required = ("tos", "privacy", "risk", "refund", "security")
    for slug in required:
        stt = _get_legal_accept(user_id, slug) or {}
        if not bool(stt.get("accepted")):
            return False
    return True

def render_legal_and_docs_admin(user_id: str):
    """
    Admin: Legal & Documentation
    - Prefer on-disk markdown under legal/ (or APP_LEGAL_DIR).
    - Fall back to embedded MD constants if files are missing.
    - Preserve acceptance toggles for ToS and Privacy.
    """
    st.markdown("<div class='sub-header'>Legal & Documentation</div>", unsafe_allow_html=True)

    # Optional loader (defined earlier per prior patch); function safely absent-tolerant
    def _load_external(kind: str):
        try:
            content, where = load_legal_markdown(kind)  # returns (text|None, pathstr)
            return content, where
        except Exception:
            return None, ""

    # Safely resolve embedded text constants (some projects omit a few)
    TERMS_TXT    = locals().get("TERMS_MD", None)
    PRIVACY_TXT  = locals().get("PRIVACY_MD", None)
    RISK_TXT     = locals().get("RISK_MD", None)
    SECURITY_TXT = locals().get("SECURITY_MD", None)
    README_TXT   = locals().get("README_MD", None)  # project overview

    # Load all docs with preference order: file -> embedded -> None
    def _resolve(kind: str, embedded_text: str | None):
        file_text, where = _load_external(kind)
        if file_text:
            return _fill_legal(file_text), (where or "(file)"), True
        if embedded_text:
            return _fill_legal(embedded_text), "(embedded)", False
        return None, "", False

    # Resolve each doc
    terms_md,    terms_src,    terms_from_file    = _resolve("terms",   TERMS_TXT)
    privacy_md,  privacy_src,  privacy_from_file  = _resolve("privacy", PRIVACY_TXT)
    risk_md,     risk_src,     risk_from_file     = _resolve("risk",    RISK_TXT)
    refund_md,   refund_src,   refund_from_file   = _resolve("refund",  None)         # optional
    security_md, security_src, security_from_file = _resolve("security", SECURITY_TXT)

    # README is not part of the legal loader; try to load via privacy loader key "readme" only if you created it.
    # Otherwise use embedded README_MD when provided.
    try:
        readme_file_text, readme_file_src = load_legal_markdown("readme")
    except Exception:
        readme_file_text, readme_file_src = None, ""
    if readme_file_text:
        readme_md, readme_src, readme_from_file = _fill_legal(readme_file_text), readme_file_src, True
    elif README_TXT:
        readme_md, readme_src, readme_from_file = _fill_legal(README_TXT), "(embedded)", False
    else:
        readme_md, readme_src, readme_from_file = None, "", False

    # Status line
    st.caption(
        "Status: "
        f"terms={'ok' if terms_md else 'missing'}, "
        f"privacy={'ok' if privacy_md else 'missing'}, "
        f"risk={'ok' if risk_md else 'missing'}, "
        f"refund={'ok' if refund_md else 'missing'}, "
        f"security={'ok' if security_md else 'missing'}"
    )

    # Helper to render an expander + download button
    def _render_section(title: str, md: str | None, fname: str, src: str, from_file: bool, expand_if_missing: bool = False):
        with st.expander(title, expanded=(expand_if_missing and not md)):
            if md:
                st.markdown(md)
                if src:
                    st.caption(f"Source: {src} {'(file)' if from_file else ''}")
                st.download_button(
                    label=f"Download {fname}",
                    data=md.encode("utf-8"),
                    file_name=fname,
                    mime="text/markdown",
                    key=f"dl_{fname.replace('.', '_')}"
                )
            else:
                st.warning(f"{fname} not found. Add it under a 'legal/' folder or set APP_LEGAL_DIR.")

    # Render core docs
    _render_section("Terms of Service",  terms_md,   "terms.md",    terms_src,   terms_from_file,   expand_if_missing=True)
    _render_section("Privacy Policy",    privacy_md, "privacy.md",  privacy_src, privacy_from_file, expand_if_missing=True)

    # Optional docs
    _render_section("Trading Risk Disclosure", risk_md,     "risk.md",     risk_src,     risk_from_file,     expand_if_missing=False)
    _render_section("Refund Policy",           refund_md,   "refund.md",   refund_src,   refund_from_file,   expand_if_missing=False)
    _render_section("Security Overview",       security_md, "security.md", security_src, security_from_file, expand_if_missing=False)

    # README / Overview (optional, not a legal requirement)
    if readme_md:
        _render_section("README (Overview)", readme_md, "README.md", readme_src, readme_from_file, expand_if_missing=False)

    st.markdown("---")

    # Acceptance state (kept for backward-compat or manual re-consent)
    states = {s: (_get_legal_accept(user_id, s) or {}) for s in ("tos", "privacy", "risk", "refund", "security")}

    r1c1, r1c2, r1c3 = st.columns(3)
    with r1c1:
        tos_ck = st.checkbox("I agree to the Terms of Service", value=bool(states["tos"].get("accepted")), key="tos_ck")
        if st.button("Save ToS Acceptance", key="tos_btn"):
            ok = _save_legal_accept(user_id, "tos")
            st.success("Saved." if ok else "Could not save (Redis).")

    with r1c2:
        priv_ck = st.checkbox("I agree to the Privacy Policy", value=bool(states["privacy"].get("accepted")), key="priv_ck")
        if st.button("Save Privacy Acceptance", key="priv_btn"):
            ok = _save_legal_accept(user_id, "privacy")
            st.success("Saved." if ok else "Could not save (Redis).")

    with r1c3:
        risk_ck = st.checkbox("I agree to the Risk Disclosure", value=bool(states["risk"].get("accepted")), key="risk_ck")
        if st.button("Save Risk Acceptance", key="risk_btn"):
            ok = _save_legal_accept(user_id, "risk")
            st.success("Saved." if ok else "Could not save (Redis).")

    r2c1, r2c2, _ = st.columns(3)
    with r2c1:
        refund_ck = st.checkbox("I agree to the Refund Policy", value=bool(states["refund"].get("accepted")), key="refund_ck")
        if st.button("Save Refund Acceptance", key="refund_btn"):
            ok = _save_legal_accept(user_id, "refund")
            st.success("Saved." if ok else "Could not save (Redis).")

    with r2c2:
        sec_ck = st.checkbox("I agree to the Security Overview", value=bool(states["security"].get("accepted")), key="security_ck")
        if st.button("Save Security Acceptance", key="security_btn"):
            ok = _save_legal_accept(user_id, "security")
            st.success("Saved." if ok else "Could not save (Redis).")

    st.caption(
        " · ".join([
            f"ToS: {'Accepted' if (tos_ck or states['tos'].get('accepted')) else 'Not accepted'}",
            f"Privacy: {'Accepted' if (priv_ck or states['privacy'].get('accepted')) else 'Not accepted'}",
            f"Risk: {'Accepted' if (risk_ck or states['risk'].get('accepted')) else 'Not accepted'}",
            f"Refund: {'Accepted' if (refund_ck or states['refund'].get('accepted')) else 'Not accepted'}",
            f"Security: {'Accepted' if (sec_ck or states['security'].get('accepted')) else 'Not accepted'}",
        ])
    )

# =============================== Admin Page =====================================
def show_admin_page(user_id: str):
    """Admin/Profile: manage account, subscription, legal, and Alpaca API credentials."""
    import os
    from datetime import datetime, timedelta
    from urllib.parse import urlencode

    import streamlit as st
    try:
        from common.utils.redis_cache import get_redis_client as _get_rc
    except Exception:
        _get_rc = lambda: None

    # Optional legal consent helper
    try:
        from common.legal import user_has_legal_consent
    except Exception:
        # Optional legal consent helper (do NOT fail-open)
        try:
            from common.legal import user_has_legal_consent as _uhlc
        except Exception:
            _uhlc = globals().get("user_has_legal_consent", lambda _uid: False)
        user_has_legal_consent = _uhlc

    # ── Top bar: header (left) + Logout (right)
    bar_l, bar_r = st.columns([1, 0.20])
    with bar_l:
        st.markdown('<div class="sub-header">Account & Admin</div>', unsafe_allow_html=True)
    with bar_r:
        if st.button("Logout", key="btn_logout_top", type="secondary"):
            # must not use a bare `return` here
            logout_everywhere()
            st.session_state.clear()
            st.rerun()

    if not user_id:
        st.info("Please log in to manage your account.")
        return

    # ---------- Redis ----------
    rc = _get_rc()

    # ---------- Helpers ----------
    def _get_user_email(uid: str) -> str | None:
        try:
            return rc.get(f"user:{uid}:email") if rc else None
        except Exception:
            return None

    def _set_user_email(uid: str, email: str) -> bool:
        try:
            if not (rc and email):
                return False
            rc.set(f"user:{uid}:email", email.strip())
            rc.set(f"email:{email.strip().lower()}", uid)  # reverse map for webhooks
            return True
        except Exception:
            return False

    def _get_billing(uid: str) -> dict:
        try:
            if not rc:
                return {}
            h = rc.hgetall(f"user:{uid}:billing") or {}
            return {
                "stripe_customer_id": h.get("stripe_customer_id", ""),
                "stripe_subscription_id": h.get("stripe_subscription_id", ""),
            }
        except Exception:
            return {}

    def _get_worker_hb(uid: str) -> tuple[bool, str]:
        try:
            ts = rc.get(f"user:{uid}:worker_hb") if rc else None
            if not ts:
                return (False, "No heartbeat yet")
            try:
                dt = datetime.fromisoformat(ts)
            except Exception:
                return (False, "Invalid timestamp")
            age = datetime.utcnow() - dt
            recent = age <= timedelta(minutes=5)
            label = f"{'OK' if recent else 'STALE'}; last seen {max(0, int(age.total_seconds() // 60))}m ago"
            return (recent, label)
        except Exception:
            return (False, "Heartbeat unavailable")

    # Subscription status (via manager or fallback)
    try:
        from common.subscription_manager import subscription_manager
        _is_active = lambda uid: bool(subscription_manager.check_user_subscription(uid))
    except Exception:
        _is_active = lambda uid: (rc.get(f"user:{uid}:active") == "true") if rc else False

    # ---------- Email (required) ----------
    email_on_file = _get_user_email(user_id)
    with st.expander("Contact Email (required)", expanded=(email_on_file is None)):
        st.caption("Used for receipts, billing, and important service updates.")
        input_email = st.text_input("Email address", value=email_on_file or "", key=f"email_{user_id}")
        if st.button("Save email", key=f"save_email_{user_id}"):
            if input_email and "@" in input_email:
                if _set_user_email(user_id, input_email):
                    st.success("Email saved.")
                    try:
                        from common.utils.marketing import klaviyo_track
                        klaviyo_track("Account Email Captured", input_email, {"user_id": user_id})
                    except Exception:
                        pass
                    st.rerun()
                else:
                    st.error("Could not save email (Redis unavailable).")
            else:
                st.warning("Please enter a valid email address.")

    # ---------- Security / Password ----------
    with st.expander("Security (Password)", expanded=False):
        st.caption(f"Change your password. Minimum length: {PASSWORD_MIN_LENGTH} characters.")

        cur_pw = st.text_input(
            "Current password",
            type="password",
            key=f"pw_cur_{user_id}",
        )
        new_pw1 = st.text_input(
            "New password",
            type="password",
            key=f"pw_new1_{user_id}",
        )
        new_pw2 = st.text_input(
            "Confirm new password",
            type="password",
            key=f"pw_new2_{user_id}",
        )

        relog = st.checkbox(
            "Log me out after changing my password (recommended)",
            value=True,
            key=f"pw_relog_{user_id}",
        )

        if st.button("Update password", key=f"pw_update_{user_id}"):
            if not rc:
                st.error("Password change unavailable (Redis not connected).")
            elif not cur_pw or not new_pw1 or not new_pw2:
                st.warning("Please fill out all password fields.")
            elif new_pw1 != new_pw2:
                st.error("New passwords do not match.")
            elif len(new_pw1) < PASSWORD_MIN_LENGTH:
                st.error(f"Password must be at least {PASSWORD_MIN_LENGTH} characters.")
            elif cur_pw == new_pw1:
                st.warning("New password must be different from your current password.")
            else:
                try:
                    stored = rc.get(_user_hash(user_id))
                    if isinstance(stored, (bytes, bytearray)):
                        stored = stored.decode("utf-8", errors="ignore")

                    if not stored:
                        st.error("No password is set for this account. Use 'Forgot password' from the login page.")
                    elif not _verify_password(cur_pw, stored or ""):
                        st.error("Current password is incorrect.")
                    else:
                        ok = _set_user_password(rc, user_id, new_pw1)
                        if ok:
                            st.success("Password updated successfully.")

                            # Clear form fields
                            for k in (f"pw_cur_{user_id}", f"pw_new1_{user_id}", f"pw_new2_{user_id}"):
                                try:
                                    st.session_state.pop(k, None)
                                except Exception:
                                    pass

                            if relog:
                                logout_everywhere()
                                try:
                                    st.session_state.clear()
                                except Exception:
                                    pass
                                st.rerun()
                        else:
                            st.error("Could not update password.")
                except Exception as e:
                    st.error(f"Password update failed: {e}")

    # ---------- Subscription & Billing ----------
    with st.expander("Subscription & Billing", expanded=False):
        is_active = _is_active(user_id)
        billing = _get_billing(user_id)

        col_l, col_r = st.columns(2)
        with col_l:
            st.metric("Subscription", "Active" if is_active else "Inactive")
            st.write("Stripe Customer ID")
            st.code(billing.get("stripe_customer_id") or "—", language="text")
            st.write("Stripe Subscription ID")
            st.code(billing.get("stripe_subscription_id") or "—", language="text")

        with col_r:
            st.subheader("Manage")
            base = (
                os.getenv("STRIPE_PAYMENT_LINK")
                or os.getenv("STRIPE_DIRECT_CHECKOUT_URL")
                or ""
            ).strip()

            prefill_email = _get_user_email(user_id)

            if base:
                q = {"client_reference_id": user_id}
                if prefill_email:
                    q["prefilled_email"] = prefill_email
                sep = "&" if "?" in base else "?"
                checkout_url = f"{base}{sep}{urlencode(q)}"
                st.link_button(
                    "Subscribe with Stripe" if not is_active else "Change Plan (Stripe)",
                    checkout_url,
                    type="primary",
                )
                st.caption("You will be redirected to Stripe. After payment, your account activates automatically.")
            else:
                try:
                    from common.billing import create_checkout_session
                    if st.button("Proceed to Checkout", key="btn_checkout"):
                        url = create_checkout_session(user_id)
                        if url:
                            st.success("Opening checkout...")
                            st.markdown(f"[Open Stripe Checkout]({url})")
                        else:
                            st.error("Could not create Stripe Checkout session (check Stripe env vars).")
                except Exception:
                    st.caption("Checkout link not configured. Set STRIPE_PAYMENT_LINK or use the Billing Portal below.")

            st.markdown("---")

            # Billing Portal
            customer_id = billing.get("stripe_customer_id")
            if not customer_id and rc:
                try:
                    customer_id = rc.get(f"user:{user_id}:customer_id")
                except Exception:
                    pass

            portal_return = (
                os.getenv("STRIPE_PORTAL_RETURN_URL")
                or os.getenv("APP_URL")
                or os.getenv("APP_BASE_URL")
                or ""
            )
            generic_portal_login = os.getenv("STRIPE_PORTAL_LOGIN_URL", "").strip()

            portal_url = None
            if customer_id:
                try:
                    from common.billing import create_billing_portal_session
                    if portal_return:
                        portal_url = create_billing_portal_session(customer_id, portal_return)
                except Exception:
                    portal_url = None

                if not portal_url:
                    try:
                        import stripe
                        stripe.api_key = os.getenv("STRIPE_SECRET_KEY", "")
                        if stripe.api_key:
                            sess = stripe.billing_portal.Session.create(
                                customer=customer_id,
                                return_url=portal_return or "https://example.com",
                            )
                            portal_url = sess.url
                        else:
                            st.caption("Set STRIPE_SECRET_KEY to enable the Billing Portal link.")
                    except Exception as e:
                        st.error(f"Could not create Billing Portal session: {e}")

                if portal_url:
                    st.link_button("Open Billing Portal", portal_url)
                    st.caption("Update payment methods, view invoices, or cancel your subscription.")
                elif generic_portal_login:
                    st.link_button("Open Billing Portal (Login)", generic_portal_login)
                    st.caption("Use your email to receive a secure sign-in link.")
                else:
                    st.caption("Billing Portal unavailable — set STRIPE_SECRET_KEY or STRIPE_PORTAL_LOGIN_URL.")
            else:
                if generic_portal_login:
                    st.link_button("Open Billing Portal (Login)", generic_portal_login)
                    st.caption("After your first checkout we will link you directly to your portal.")
                else:
                    st.caption("Billing Portal will be available after your first successful checkout.")

    st.markdown("---")

    # ---------- Legal & Documentation (with acceptance) ----------
    render_legal_and_docs_admin(user_id)

    # ---------- Alpaca credentials (Admin is single source of truth) ----------
    st.subheader("Alpaca API Credentials")
    try:
        from common.alpaca_utils import (
            load_alpaca_credentials,
            save_alpaca_credentials,
            initialize_alpaca_api,
            initialize_alpaca_for_mode,
        )
    except Exception as e:
        st.error(f"Failed to import alpaca_utils: {e}")
        return

    # Default Paper/Live for admin radio from saved settings
    try:
        mode_raw = str((rc.hget(f"user:{user_id}:settings", "trading_mode") if rc else "Paper Trading") or "Paper Trading").lower()
    except Exception:
        mode_raw = "paper"

    side_index = 0 if "paper" in mode_raw else 1
    side = st.radio("Credential Set", ["Paper", "Live"], horizontal=True, index=side_index, key="admin_alpaca_side")
    scope = "paper" if side == "Paper" else "live"

    stored = load_alpaca_credentials(user_id) or {}
    if scope == "paper":
        stored_key = stored.get("api_key_paper", "")
        stored_sec = stored.get("secret_key_paper", "")
        default_base = "https://paper-api.alpaca.markets"
    else:
        stored_key = stored.get("api_key_live", "")
        stored_sec = stored.get("secret_key_live", "")
        default_base = "https://api.alpaca.markets"

    with st.form(f"alpaca_{scope}_form", clear_on_submit=False):
        base_url = st.selectbox(
            "Base URL",
            ["https://paper-api.alpaca.markets", "https://api.alpaca.markets"],
            index=(0 if scope == "paper" else 1),
            key=f"base_{scope}"
        )

        col_inputs, col_eye = st.columns([6, 1], gap="small")
        with col_eye:
            # toggle must have a label; fallback to checkbox for older Streamlit
            try:
                show_saved = st.toggle("Show saved", value=False, key=f"reveal_{scope}",
                                       help="Temporarily reveal saved credentials")
            except TypeError:
                show_saved = st.checkbox("Show saved", value=False, key=f"reveal_{scope}",
                                         help="Temporarily reveal saved credentials")

        with col_inputs:
            api_key = st.text_input(
                "API Key",
                value=(stored_key if show_saved else ""),
                type=("default" if (show_saved and stored_key) else "password"),
                placeholder="Enter new or leave blank to keep current",
                key=f"k_{scope}",
            )
            secret_key = st.text_input(
                "Secret Key",
                value=(stored_sec if show_saved else ""),
                type=("default" if (show_saved and stored_sec) else "password"),
                placeholder="Enter new or leave blank to keep current",
                key=f"s_{scope}",
            )

        c1, c2 = st.columns([1, 1])
        test_only    = c1.form_submit_button("Test Connection")
        save_connect = c2.form_submit_button("Save & Connect")

    if test_only or save_connect:
        use_key  = (api_key or stored_key).strip()
        use_sec  = (secret_key or stored_sec).strip()
        use_base = (base_url or default_base).strip()

        if not (use_key and use_sec):
            st.error("Please provide API Key and Secret (or save them first).")
            st.stop()

        ok = initialize_alpaca_api(use_key, use_sec, use_base)
        if not ok:
            st.error("Could not connect to Alpaca with these credentials.")
            st.stop()

        st.success("Connection OK.")

        if save_connect:
            target_mode = "Paper Trading" if scope == "paper" else "Live Trading"

            # Gate Live mode on legal consent
            if scope == "live" and not user_has_legal_consent(user_id):
                st.error("You must accept the Terms of Service and Privacy Policy in Admin → Legal & Documentation before enabling Live Trading.")
                st.stop()

            if scope == "paper":
                saved = save_alpaca_credentials(user_id, api_key_paper=use_key, secret_key_paper=use_sec)
            else:
                saved = save_alpaca_credentials(user_id, api_key_live=use_key, secret_key_live=use_sec)

            if not saved:
                st.error("Could not save credentials (Redis).")
                st.stop()

            initialize_alpaca_for_mode(user_id, target_mode)
            st.session_state["alpaca_configured"] = True
            st.session_state["nav_override"] = "Dashboard"
            st.toast(f"Connected and switched to {target_mode}")
            st.rerun()

    st.caption(
        "Credentials on file for this mode."
        if (stored_key and stored_sec) else
        "No credentials saved for this mode yet."
    )
    st.markdown("---")

    # ---------- Diagnostics ----------
    with st.expander("Diagnostics"):
        try:
            from common.config import config as _cfg
            st.write({"alpaca_feed": getattr(_cfg, "ALPACA_FEED", "iex")})
        except Exception:
            st.caption("alpaca_feed unavailable")
        try:
            if rc:
                try:
                    hb_ok, hb_label = _get_worker_hb(user_id)
                    st.write({"worker": hb_label})
                except Exception:
                    hb = rc.get(f"user:{user_id}:worker_hb")
                    st.write({"worker_hb": hb or "n/a"})
                last = rc.get(f"user:{user_id}:last_cycle_summary")
                if last:
                    st.code(last, language="json")
        except Exception:
            pass

        # ---------- Danger zone ----------
        st.markdown("---")
        with st.expander("Delete Account", expanded=False):
            st.warning("Deleting your account will also cancel your Stripe subscription. This action is permanent.")

            ack = st.checkbox("I understand this is permanent and will cancel my active Stripe subscription.", value=False)
            confirm_text = st.text_input("Type DELETE to confirm", "", key="del_confirm")
            do_delete = st.button("Permanently delete my account and cancel subscription", type="primary", key="btn_delete_hard")

            if do_delete:
                if not ack:
                    st.error("Please check the confirmation box.")
                    st.stop()
                if confirm_text.strip().upper() != "DELETE":
                    st.error("Please type DELETE to confirm.")
                    st.stop()

                # Redis + billing refs
                try:
                    billing2 = rc.hgetall(f"user:{user_id}:billing") if rc else {}
                except Exception:
                    billing2 = {}

                sub_id = (billing2 or {}).get("stripe_subscription_id")
                customer_id = (billing2 or {}).get("stripe_customer_id")

                # Stripe key required
                try:
                    import stripe
                    stripe.api_key = os.getenv("STRIPE_SECRET_KEY", "")
                except Exception:
                    stripe = None

                if not (stripe and stripe.api_key):
                    portal_login = os.getenv("STRIPE_PORTAL_LOGIN_URL", "")
                    st.error("Stripe is not configured here (missing STRIPE_SECRET_KEY). Deletion aborted.")
                    if portal_login:
                        st.link_button("Open Billing Portal (Login)", portal_login)
                    st.stop()

                # If no saved subscription id, try to locate one by customer
                if not sub_id and customer_id:
                    try:
                        subs = stripe.Subscription.list(customer=customer_id, status="all", limit=5)
                        if subs and subs.data:
                            active = [s for s in subs.data if s.status in ("active", "trialing")]
                            sub_id = (active[0].id if active else subs.data[0].id)
                    except Exception:
                        pass

                # Cancel subscription if found
                if sub_id:
                    try:
                        stripe.Subscription.delete(sub_id)
                    except Exception as e:
                        st.error(f"Could not cancel your Stripe subscription: {e}")
                        st.stop()

                # Clean up Redis keys
                try:
                    if rc:
                        p = rc.pipeline()
                        u = user_id
                        p.set(f"user:{u}:active", "false")
                        p.srem("subs:active", u)
                        p.delete(f"user:{u}:billing")
                        p.delete(f"user:{u}:alpaca")
                        p.delete(f"user:{u}:profile")
                        p.delete(f"user:{u}:data")
                        p.delete(f"user:{u}:settings")
                        p.delete(f"user:{u}:watchlist")
                        p.delete(f"user:{u}:mode")
                        # reverse indexes
                        if customer_id:
                            p.delete(f"stripe:customer:{customer_id}:user_id")
                            p.delete(f"cust:{customer_id}")
                        try:
                            email_val = rc.get(f"user:{u}:email")
                            if email_val:
                                p.delete(f"email:{str(email_val).strip().lower()}")
                        except Exception:
                            pass
                        p.delete(f"user:{u}:email")
                        p.execute()
                except Exception as e:
                    st.error(f"Failed to clean up account data: {e}")
                    st.stop()

                st.success("Your account has been deleted and any Stripe subscription was canceled.")
                logout_everywhere()
                st.stop()
                
def show_settings_page(user_id: str | None = None):
    """
    Auth-gated Settings page:
      - Watchlist editor (+ toggle to use it)
      - Trading & Risk sliders/toggles
      - Day-trading controls
      - Mode picker (Paper/Live) — creds managed in Admin only
    """
    import json
    import streamlit as st

    # Require auth; show login if not authenticated
    if not st.session_state.get("logged_in", False):
        try:
            show_login_page()  # your app's login view
        except Exception:
            st.error("Please log in to access Settings.")
        return

    uid = (user_id or st.session_state.get("user_id") or "default")
    st.markdown('<div class="main-header"><h1>Settings</h1><p>Control watchlists & trading behavior</p></div>', unsafe_allow_html=True)

    # Render UI
    render_watchlist_and_settings(uid)


def render_watchlist_and_settings(uid: str):
    """
    Renders the watchlist editor and all trading/risk settings.
    Adds Quick Presets (Conservative / Balanced / Aggressive) that populate widgets.
    """
    import os
    import json
    import streamlit as st
    from common.config import config
    from common.utils.redis_cache import get_redis_client
    from common.utils.key_utils import redis_key
    from common.utils.watchlist import get_current_universe

    rc = get_redis_client()

    # --- Helpers for bytes↔str and widget state ---------------------------------
    def _b2s(x):
        if isinstance(x, (bytes, bytearray)):
            return x.decode("utf-8", errors="ignore")
        return x if isinstance(x, str) else str(x)

    def _decode_map(d):
        if not isinstance(d, dict):
            return {}
        out = {}
        for k, v in d.items():
            kk = _b2s(k)
            vv = _b2s(v)
            out[kk] = vv
        return out

    def _ensure_state(key, default):
        if key not in st.session_state:
            st.session_state[key] = default

    # ---- Redis decode helpers (handle bytes vs str) ----
    def _dec(x):
        return x.decode("utf-8") if isinstance(x, (bytes, bytearray)) else x

    def r_get(key):
        if not rc:
            return None
        v = rc.get(key)
        if v is None and isinstance(key, str):
            try:
                v = rc.get(key.encode("utf-8"))
            except Exception:
                pass
        return _dec(v) if v is not None else None

    def r_hget(name, field):
        if not rc:
            return None
        v = rc.hget(name, field)
        if v is None and isinstance(field, str):
            try:
                v = rc.hget(name, field.encode("utf-8"))
            except Exception:
                pass
        return _dec(v) if v is not None else None

    def r_hgetall_decoded(name):
        if not rc:
            return {}
        raw = rc.hgetall(name) or {}
        # Support both bytes->bytes and str->str maps
        try:
            return { _dec(k): _dec(v) for k, v in raw.items() }
        except Exception:
            # If already str->str
            return raw

    # --- Legal consent helpers (used to gate Live Trading) ---
    def _truthy(v) -> bool:
        s = str(v).lower()
        return s in ("1", "true", "yes", "on")

    def user_has_legal_consent(uid: str) -> bool:
        try:
            if not rc:
                return False
            h = rc.hgetall(f"user:{uid}:legal") or {}
            return (
                _truthy(h.get("tos_accepted"))
                and _truthy(h.get("privacy_accepted"))
                and _truthy(h.get("risk_acknowledged"))
            )
        except Exception:
            return False

    def _stretch_kwargs(**kwargs):
        return {}

    # ===========================
    # Watchlist Editor
    # ===========================
    st.subheader("My Watchlist")
    st.caption("Choose the symbols you want the bot to trade. Enable usage of your list below.")

    wl_key = redis_key("WATCHLIST", user_id=uid)

    def _normalize_symbols(parts):
        out, seen = [], set()
        for p in parts:
            s = str(p).strip().upper().replace(".", "-").replace(" ", "")
            if not s:
                continue
            if all(ch.isalnum() or ch == "-" for ch in s):
                if s not in seen:
                    out.append(s)
                    seen.add(s)
        return out[:500]

    def _validate_symbols_best_effort(symbols):
        try:
            from common import api_manager
            client = api_manager.get_api() or api_manager.initialize_api()
            if not client:
                return symbols, []
            valid, invalid = [], []
            for sym in symbols[:200]:
                asset = api_manager.safe_api_call(client.get_asset, sym)
                if asset is None:
                    valid.append(sym); continue
                tradable = getattr(asset, "tradable", True)
                status = getattr(asset, "status", "active")
                (valid if tradable and str(status).lower() == "active" else invalid).append(sym)
            return valid, invalid
        except Exception:
            return symbols, []

    def _get_user_watchlist(uid: str):
        try:
            if rc:
                raw = r_get(wl_key) or r_get(f"user:{uid}:watchlist") or ""
                parts = [p.strip() for p in str(raw).replace("\n", ",").split(",") if p.strip()]
                return _normalize_symbols(parts)
        except Exception:
            pass
        return []

    existing = _get_user_watchlist(uid)
    placeholder = "AAPL, MSFT, NVDA, TSLA, AMZN"
    tickers_text = st.text_area(
        "Tickers (comma or newline separated)",
        value=", ".join(existing) if existing else "",
        placeholder=placeholder,
        height=100,
        key=f"watchlist_text_{uid}",
    )

    cols = st.columns([1, 1, 2])
    with cols[0]:
        try:
            raw_toggle = rc.hget(f"user:{uid}:settings", "use_custom_watchlist") if rc else None
            current_toggle = str(_b2s(raw_toggle)).strip().lower() in ("1", "true", "yes", "on")
        except Exception:
            current_toggle = False

        use_custom = st.toggle(
            "Use my custom watchlist",
            value=current_toggle,
            help="When ON, the worker uses your list (optimizers may build from it).",
            key=f"use_custom_watchlist_{uid}",
        )

    with cols[1]:
        btn_save_wl = st.button("Save Watchlist", **_stretch_kwargs(width="stretch"), key=f"save_watchlist_{uid}")

    # Persist toggle immediately
    try:
        if rc:
            rc.hset(
                f"user:{uid}:settings",
                mapping={"use_custom_watchlist": "true" if use_custom else "false"},
            )
    except Exception:
        pass

    if btn_save_wl:
        parts = [p for chunk in tickers_text.replace("\n", ",").split(",") for p in [chunk] if p]
        normalized = _normalize_symbols(parts)
        valid, invalid = _validate_symbols_best_effort(normalized)
        try:
            if rc:
                csv_val = ",".join(valid)
                rc.set(wl_key, csv_val)
                rc.set(f"user:{uid}:watchlist", csv_val)  # legacy alias
                st.success(f"Saved {len(valid)} tickers.")
                if invalid:
                    st.warning(
                        f"Ignored {len(invalid)} invalid/untradable tickers: "
                        f"{', '.join(invalid[:10])}{'…' if len(invalid) > 10 else ''}"
                    )
                st.rerun()
            else:
                st.error("Could not save watchlist (Redis unavailable).")
        except Exception as e:
            st.error(f"Could not save watchlist: {e}")

    st.markdown("---")
    eff = get_current_universe()
    st.caption("Effective universe (what the worker will trade):")
    st.code(", ".join(eff) if eff else "(empty)")

    # ===========================
    # V2 Decision, Risk & Execution Controls
    # ===========================
    st.subheader("V2 Trading Controls")
    st.caption(
        "Only controls used by the canonical V2 day-trading pipeline are shown. "
        "Legacy Kelly, RL, sentiment and fail-open controls are intentionally hidden and disabled."
    )

    defaults = {
        "trading_mode": "Paper Trading",
        "execution_mode": "shadow",
        "min_setup_score": 70.0,
        "min_model_probability": 0.60,
        "day_risk_pct": 0.0025,
        "day_max_notional_pct": 0.10,
        "max_trade_amount": 5_000.0,
        "max_positions": 5,
        "max_trades_per_cycle": 1,
        "watchlist_limit": 20,
        "trade_cooldown_minutes": 30,
        "day_watchlist_size": 50,
        "day_price_min": 2.0,
        "day_price_max": 500.0,
        "day_min_dollar_vol": 1_000_000,
        "model_retrain_frequency_hours": 24,
        "watchlist_refresh_seconds": 60,
        "shadow_outcome_horizons_min": "15,30,60",
    }

    raw = {}
    try:
        if rc:
            raw = _decode_map(rc.hgetall(f"user:{uid}:settings") or {})
    except Exception as exc:
        st.warning(f"Could not load saved settings: {exc}")

    def _pick(*names, default=None):
        for name in names:
            value = raw.get(name)
            if value is not None and str(value).strip() != "":
                return value
        return default

    def _as_float(value, default):
        try:
            return float(value)
        except Exception:
            return float(default)

    def _as_int(value, default):
        try:
            return int(float(value))
        except Exception:
            return int(default)

    current = {
        "trading_mode": str(_pick("trading_mode", default=defaults["trading_mode"])),
        "execution_mode": str(_pick("execution_mode", "EXECUTION_MODE", default=defaults["execution_mode"])).lower(),
        "min_setup_score": _as_float(_pick("min_setup_score", "MIN_SETUP_SCORE"), defaults["min_setup_score"]),
        "min_model_probability": _as_float(_pick("min_model_probability", "MIN_MODEL_PROBABILITY"), defaults["min_model_probability"]),
        "day_risk_pct": _as_float(_pick("day_risk_pct", "DAY_RISK_PCT"), defaults["day_risk_pct"]),
        "day_max_notional_pct": _as_float(_pick("day_max_notional_pct", "DAY_MAX_NOTIONAL_PCT"), defaults["day_max_notional_pct"]),
        "max_trade_amount": _as_float(_pick("max_trade_amount", "MAX_TRADE_AMOUNT"), defaults["max_trade_amount"]),
        "max_positions": _as_int(_pick("max_positions", "MAX_POSITIONS"), defaults["max_positions"]),
        "max_trades_per_cycle": _as_int(_pick("MAX_TRADES_PER_CYCLE", "max_trades_per_cycle"), defaults["max_trades_per_cycle"]),
        "watchlist_limit": _as_int(_pick("WATCHLIST_LIMIT", "watchlist_limit"), defaults["watchlist_limit"]),
        "trade_cooldown_minutes": _as_int(_pick("TRADE_COOLDOWN_MINUTES", "trade_cooldown_minutes"), defaults["trade_cooldown_minutes"]),
        "day_watchlist_size": _as_int(_pick("DAY_WATCHLIST_SIZE", "day_watchlist_size"), defaults["day_watchlist_size"]),
        "day_price_min": _as_float(_pick("DAY_PRICE_MIN", "day_price_min"), defaults["day_price_min"]),
        "day_price_max": _as_float(_pick("DAY_PRICE_MAX", "day_price_max"), defaults["day_price_max"]),
        "day_min_dollar_vol": _as_int(_pick("DAY_MIN_DOLLAR_VOL", "day_min_dollar_vol"), defaults["day_min_dollar_vol"]),
        "model_retrain_frequency_hours": _as_int(_pick("MODEL_RETRAIN_FREQUENCY_HOURS", "model_retrain_frequency_hours"), defaults["model_retrain_frequency_hours"]),
        "watchlist_refresh_seconds": _as_int(_pick("WATCHLIST_REFRESH_SECONDS", "watchlist_refresh_seconds"), defaults["watchlist_refresh_seconds"]),
        "shadow_outcome_horizons_min": str(_pick("SHADOW_OUTCOME_HORIZONS_MIN", "shadow_outcome_horizons_min", default=defaults["shadow_outcome_horizons_min"])),
    }
    if current["execution_mode"] not in {"shadow", "paper", "live"}:
        current["execution_mode"] = "shadow"
    if "live" not in current["trading_mode"].lower():
        current["trading_mode"] = "Paper Trading"
    else:
        current["trading_mode"] = "Live Trading"

    account_key = f"v2_account_mode_{uid}"
    execution_key = f"v2_execution_mode_{uid}"
    setup_key = f"v2_setup_score_{uid}"
    probability_key = f"v2_model_probability_{uid}"
    risk_key = f"v2_risk_percent_{uid}"
    notional_key = f"v2_notional_percent_{uid}"
    max_amount_key = f"v2_max_trade_amount_{uid}"
    max_positions_key = f"v2_max_positions_{uid}"
    max_cycle_key = f"v2_max_cycle_{uid}"
    cooldown_key = f"v2_cooldown_{uid}"
    watchlist_size_key = f"v2_watchlist_size_{uid}"
    per_cycle_key = f"v2_per_cycle_{uid}"
    price_min_key = f"v2_price_min_{uid}"
    price_max_key = f"v2_price_max_{uid}"
    dollar_volume_key = f"v2_dollar_volume_{uid}"
    retrain_key = f"v2_retrain_hours_{uid}"
    refresh_key = f"v2_watchlist_refresh_{uid}"
    horizons_key = f"v2_outcome_horizons_{uid}"

    execution_labels = {
        "Shadow — decisions and outcomes only": "shadow",
        "Paper — submit Alpaca paper brackets": "paper",
        "Live — submit Alpaca live brackets": "live",
    }
    reverse_execution_labels = {value: label for label, value in execution_labels.items()}

    _ensure_state(account_key, current["trading_mode"])
    _ensure_state(execution_key, reverse_execution_labels[current["execution_mode"]])
    _ensure_state(setup_key, float(current["min_setup_score"]))
    _ensure_state(probability_key, float(current["min_model_probability"]))
    _ensure_state(risk_key, float(current["day_risk_pct"]) * 100.0)
    _ensure_state(notional_key, float(current["day_max_notional_pct"]) * 100.0)
    _ensure_state(max_amount_key, float(current["max_trade_amount"]))
    _ensure_state(max_positions_key, int(current["max_positions"]))
    _ensure_state(max_cycle_key, max(1, int(current["max_trades_per_cycle"])))
    _ensure_state(cooldown_key, int(current["trade_cooldown_minutes"]))
    _ensure_state(watchlist_size_key, int(current["day_watchlist_size"]))
    _ensure_state(per_cycle_key, int(current["watchlist_limit"]))
    _ensure_state(price_min_key, float(current["day_price_min"]))
    _ensure_state(price_max_key, float(current["day_price_max"]))
    _ensure_state(dollar_volume_key, int(current["day_min_dollar_vol"]))
    _ensure_state(retrain_key, int(current["model_retrain_frequency_hours"]))
    _ensure_state(refresh_key, int(current["watchlist_refresh_seconds"]))
    _ensure_state(horizons_key, current["shadow_outcome_horizons_min"])

    mode_col, execution_col = st.columns(2)
    with mode_col:
        trading_mode = st.selectbox(
            "Alpaca Account Scope",
            ["Paper Trading", "Live Trading"],
            key=account_key,
            help="Selects which saved Alpaca credentials the worker connects to.",
        )
    with execution_col:
        execution_label = st.selectbox(
            "Execution Mode",
            list(execution_labels.keys()),
            key=execution_key,
        )
        execution_mode = execution_labels[execution_label]

    if execution_mode == "shadow":
        st.success("Shadow mode: no broker orders or position changes are sent.")
    elif execution_mode == "paper":
        st.warning("Paper mode can submit bracket orders to the connected Alpaca paper account.")
    else:
        live_lock = os.getenv("ENABLE_LIVE_AUTOTRADE", "0").strip().lower() in {"1", "true", "yes", "on"}
        if live_lock:
            st.error("Live execution is server-armed. Verify scope and risk before saving.")
        else:
            st.error("Live execution remains locked by ENABLE_LIVE_AUTOTRADE=False.")

    st.markdown("#### Decision Gates")
    gate_a, gate_b = st.columns(2)
    with gate_a:
        min_setup_score = st.slider(
            "Minimum Setup Quality (0–100)",
            min_value=55.0,
            max_value=95.0,
            step=1.0,
            key=setup_key,
            help="Transparent technical setup score; not a probability of profit.",
        )
    with gate_b:
        min_model_probability = st.slider(
            "Minimum Validated Model Probability",
            min_value=0.50,
            max_value=0.85,
            step=0.01,
            key=probability_key,
            help="Used only when the ticker model passes chronological holdout gates.",
        )

    st.markdown("#### Position Risk")
    risk_a, risk_b, risk_c = st.columns(3)
    with risk_a:
        risk_percent = st.number_input(
            "Account Risk per Trade (%)",
            min_value=0.05,
            max_value=2.00,
            step=0.05,
            key=risk_key,
        )
    with risk_b:
        notional_percent = st.number_input(
            "Maximum Position Notional (%)",
            min_value=1.0,
            max_value=25.0,
            step=1.0,
            key=notional_key,
        )
    with risk_c:
        max_trade_amount = st.number_input(
            "Absolute Position Cap ($)",
            min_value=100.0,
            max_value=1_000_000.0,
            step=100.0,
            key=max_amount_key,
        )

    st.caption(
        "Quantity is calculated from entry-to-stop risk and then capped by notional exposure, "
        "buying power and the absolute position cap. The engine never forces a one-share trade."
    )

    with st.expander("Monitoring universe and cadence", expanded=True):
        a, b, c = st.columns(3)
        with a:
            max_positions = st.number_input("Maximum Open Positions", 1, 50, key=max_positions_key)
            max_trades_per_cycle = st.number_input("Maximum New Entries per Cycle", 1, 10, key=max_cycle_key)
            cooldown_minutes = st.number_input("Symbol Cooldown (minutes)", 0, 1440, key=cooldown_key)
        with b:
            day_watchlist_size = st.number_input("Scanner List Size", 5, 200, key=watchlist_size_key)
            watchlist_limit = st.number_input("Symbols Evaluated per Cycle", 1, 200, key=per_cycle_key)
            watchlist_refresh_seconds = st.number_input("Scanner Refresh (seconds)", 10, 3600, key=refresh_key)
        with c:
            price_min = st.number_input("Minimum Price ($)", 0.5, 1000.0, key=price_min_key)
            price_max = st.number_input("Maximum Price ($)", 1.0, 3000.0, key=price_max_key)
            minimum_dollar_volume = st.number_input(
                "Minimum 5-Minute Dollar Volume ($)",
                100_000,
                100_000_000,
                step=100_000,
                key=dollar_volume_key,
            )

    with st.expander("Model and shadow validation cadence", expanded=False):
        model_retrain_hours = st.number_input(
            "Model Retraining Frequency (hours)",
            min_value=1,
            max_value=168,
            key=retrain_key,
        )
        outcome_horizons = st.text_input(
            "Shadow Outcome Horizons (minutes)",
            key=horizons_key,
            help="Comma-separated, positive, same-session checkpoints such as 15,30,60.",
        )
        st.caption(
            "Models still must meet server-side sample, session, holdout, precision and Brier gates. "
            "Changing the probability threshold does not make an unvalidated model eligible."
        )

    if price_min >= price_max:
        st.error("Minimum price must be lower than maximum price.")

    save_clicked = st.button("Save V2 Settings", **_stretch_kwargs(width="stretch"), key=f"save_v2_settings_{uid}")
    if save_clicked:
        if not rc:
            st.error("Redis is unavailable. Settings were not saved.")
            return
        if price_min >= price_max:
            st.error("Fix the price range before saving.")
            return

        if execution_mode == "paper" and "paper" not in trading_mode.lower():
            st.error("Paper execution requires the Alpaca paper account scope.")
            return
        if execution_mode == "live":
            if "live" not in trading_mode.lower():
                st.error("Live execution requires the Alpaca live account scope.")
                return
            if not user_has_legal_consent(uid):
                st.error("Accept the legal documents in Admin before enabling Live execution.")
                return
            live_lock = os.getenv("ENABLE_LIVE_AUTOTRADE", "0").strip().lower() in {"1", "true", "yes", "on"}
            if not live_lock:
                st.error("Live execution is server-locked. ENABLE_LIVE_AUTOTRADE must be True on the worker.")
                return

        try:
            from common.outcome_validation import parse_outcome_horizons
            parsed_horizons = parse_outcome_horizons(outcome_horizons)
            horizons_value = ",".join(str(value) for value in parsed_horizons)
        except Exception:
            horizons_value = "15,30,60"

        payload = {
            "settings_version": "v2",
            "trading_mode": trading_mode,
            "execution_mode": execution_mode,
            "EXECUTION_MODE": execution_mode,
            "MIN_SETUP_SCORE": str(float(min_setup_score)),
            "min_setup_score": str(float(min_setup_score)),
            "MIN_MODEL_PROBABILITY": str(float(min_model_probability)),
            "min_model_probability": str(float(min_model_probability)),
            "ENSEMBLE_CONFIDENCE_THRESHOLD": str(float(min_model_probability)),
            "confidence_threshold": str(float(min_model_probability)),
            "DAY_RISK_PCT": str(float(risk_percent) / 100.0),
            "day_risk_pct": str(float(risk_percent) / 100.0),
            "DAY_MAX_NOTIONAL_PCT": str(float(notional_percent) / 100.0),
            "day_max_notional_pct": str(float(notional_percent) / 100.0),
            "MAX_TRADE_AMOUNT": str(float(max_trade_amount)),
            "max_trade_amount": str(float(max_trade_amount)),
            "MAX_POSITIONS": str(int(max_positions)),
            "max_positions": str(int(max_positions)),
            "MAX_TRADES_PER_CYCLE": str(int(max_trades_per_cycle)),
            "WATCHLIST_LIMIT": str(int(watchlist_limit)),
            "TRADE_COOLDOWN_MINUTES": str(int(cooldown_minutes)),
            "DAY_TRADE_MODE": "true",
            "daytrade_mode": "true",
            "DAY_WATCHLIST_SIZE": str(int(day_watchlist_size)),
            "day_watchlist_size": str(int(day_watchlist_size)),
            "DAY_PRICE_MIN": str(float(price_min)),
            "day_price_min": str(float(price_min)),
            "DAY_PRICE_MAX": str(float(price_max)),
            "day_price_max": str(float(price_max)),
            "DAY_MIN_DOLLAR_VOL": str(int(minimum_dollar_volume)),
            "day_min_dollar_vol": str(int(minimum_dollar_volume)),
            "WATCHLIST_REFRESH_SECONDS": str(int(watchlist_refresh_seconds)),
            "MODEL_RETRAIN_FREQUENCY_HOURS": str(int(model_retrain_hours)),
            "SHADOW_OUTCOME_HORIZONS_MIN": horizons_value,
            "shadow_outcome_horizons_min": horizons_value,
            "DAY_FAILOPEN_N": "0",
            "USE_KELLY": "false",
            "use_kelly": "false",
            "ENABLE_LEGACY_SWING_EXECUTION": "false",
        }

        try:
            rc.hset(f"user:{uid}:settings", mapping=payload)
            is_paper = "paper" in trading_mode.lower()
            rc.set(
                f"user:{uid}:mode",
                json.dumps({"paper": bool(is_paper), "display": trading_mode}),
            )
            try:
                initialize_alpaca_for_mode(uid, trading_mode)
            except Exception:
                pass
            for widget_key in (
                account_key,
                execution_key,
                setup_key,
                probability_key,
                risk_key,
                notional_key,
                max_amount_key,
                max_positions_key,
                max_cycle_key,
                cooldown_key,
                watchlist_size_key,
                per_cycle_key,
                price_min_key,
                price_max_key,
                dollar_volume_key,
                retrain_key,
                refresh_key,
                horizons_key,
            ):
                st.session_state.pop(widget_key, None)
            st.success("V2 settings saved. The worker applies changes on its next settings refresh.")
            st.rerun()
        except Exception as exc:
            st.error(f"Failed to save settings: {exc}")

    with st.expander("How these controls affect decisions", expanded=False):
        st.markdown(
            """
- **Setup quality** screens transparent technical and liquidity conditions.
- **Model probability** is considered only after the model passes chronological holdout validation.
- **Risk per trade** limits loss at the planned bracket stop; **notional** and **absolute cap** can reduce size further.
- **Shadow mode** records decisions and forward outcomes but cannot place or alter broker orders.
- Fail-open candidates, Kelly sizing and the legacy RL/swing executor remain disabled in V2.
            """
        )

# === Run the app ===
if __name__ == "__main__":
    main()
