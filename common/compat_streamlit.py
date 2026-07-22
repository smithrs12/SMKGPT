# common/compat_streamlit.py
"""
Shim to silence Streamlit deprecation by mapping st.cache -> st.cache_data.
Import this module *before* any other module that uses `streamlit`.
"""
import streamlit as _st

# Redirect legacy decorator name to the modern one
try:
    if hasattr(_st, "cache"):
        _st.cache = _st.cache_data  # type: ignore[attr-defined, assignment]
except Exception:
    pass

# Re-export as `st` so callers can `from common.compat_streamlit import st`
st = _st
