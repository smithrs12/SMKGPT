# common/sentiment_analysis.py

from __future__ import annotations

import logging
import traceback
from datetime import datetime
from typing import Optional

# --- Shared config & state ---
try:
    from common.config import config
except Exception:  # fallback if config path differs
    from config import config  # type: ignore

# Redis helpers (key builder + cache client)
try:
    from common.globals import redis_cache, redis_key
except Exception:
    # Some repos place these under utils
    from common.utils.redis_cache import redis_cache  # type: ignore
    from common.utils.keys import redis_key  # type: ignore

# Trading state (for UI snapshot)
try:
    from common.trading_state import trading_state
except Exception:
    from trading_state import trading_state  # type: ignore

# Deduplicated logger
try:
    from common.utils.logger import deduped_log
except Exception:
    def deduped_log(level: str, msg: str) -> None:
        # Minimal fallback if the helper is not available
        logging.getLogger("sentiment").log(
            {"debug": logging.DEBUG, "info": logging.INFO}.get(level, logging.INFO),
            msg,
        )

logger = logging.getLogger("sentiment")

# --- Provider toggle (supports both signatures with/without user_id) ---
try:
    from common.utils.providers import is_sentiment_enabled as _is_sentiment_enabled  # type: ignore
    def is_sentiment_enabled() -> bool:
        try:
            # Repo variant that expects user_id
            return bool(_is_sentiment_enabled(config.USER_ID))  # type: ignore
        except TypeError:
            # Repo variant with no args
            return bool(_is_sentiment_enabled())  # type: ignore
except Exception:
    # If providers module is unavailable, default to disabled
    def is_sentiment_enabled() -> bool:
        return False


# === Lazy sentiment engines (only load if needed) ===
_finbert = None
_vader = None

def _ensure_engines() -> None:
    """
    Lazily initialize FinBERT (transformers) and VADER.
    Fail gracefully if either is unavailable; we'll average what we have.
    """
    global _finbert, _vader

    if _finbert is None:
        try:
            from transformers import pipeline  # type: ignore
            # FinBERT tone classifier
            _finbert = pipeline(
                "text-classification",
                model="yiyanghkust/finbert-tone",
                top_k=None,
                truncation=True,
            )
        except Exception:
            _finbert = False  # sentinel: tried and failed

    if _vader is None:
        try:
            from vaderSentiment.vaderSentiment import SentimentIntensityAnalyzer  # type: ignore
            _vader = SentimentIntensityAnalyzer()
        except Exception:
            _vader = False  # sentinel


# === Upstream text sources (News / Reddit) ===

def fetch_reddit_and_news(ticker: str) -> str:
    """
    Compose a short text blob from any available providers (NewsAPI / Finnhub / Reddit).
    This function is intentionally resilient: if a provider or key is missing,
    it returns whatever is available (possibly an empty string).
    """
    snippets = []

    # NewsAPI (if wired in repo)
    try:
        from common.utils.news_client import get_recent_headlines  # type: ignore
        news_items = get_recent_headlines(ticker, limit=10) or []
        for n in news_items:
            title = n.get("title") or ""
            desc = n.get("description") or ""
            if title:
                snippets.append(title.strip())
            if desc:
                snippets.append(desc.strip())
    except Exception:
        pass

    # Finnhub company news (if wired)
    try:
        from common.utils.finnhub_client import get_company_news  # type: ignore
        fin_items = get_company_news(ticker, limit=10) or []
        for n in fin_items:
            h = n.get("headline") or ""
            s = n.get("summary") or ""
            if h:
                snippets.append(h.strip())
            if s:
                snippets.append(s.strip())
    except Exception:
        pass

    # (Optional) Reddit / social — only if your repo defines it; else skip quietly
    try:
        from common.utils.social_client import get_reddit_snippets  # type: ignore
        r_items = get_reddit_snippets(ticker, limit=10) or []
        for r in r_items:
            if r:
                snippets.append(str(r).strip())
    except Exception:
        pass

    # Join and lightly truncate
    blob = ". ".join(s for s in snippets if s)[:5000]
    return blob


def _finbert_score(text: str) -> Optional[float]:
    """
    Map FinBERT label probabilities -> scalar in [-1, 1].
    positive -> +1, neutral -> 0, negative -> -1 (weighted by their probabilities).
    """
    if not text or not _finbert:
        return None
    if _finbert is False:
        return None

    try:
        # transformers >=4.30 returns a list[ list[ dict(label, score) ] ]
        outputs = _finbert(text[:512])  # type: ignore
        if not outputs:
            return None
        # For single input, outputs is list of candidates
        candidates = outputs[0] if isinstance(outputs, list) else outputs
        weights = {"positive": 1.0, "neutral": 0.0, "negative": -1.0}
        total = 0.0
        prob_sum = 0.0
        for c in candidates:
            label = (c.get("label") or "").lower()
            score = float(c.get("score") or 0.0)
            if label in weights:
                total += weights[label] * score
                prob_sum += score
        if prob_sum <= 0:
            return None
        return max(-1.0, min(1.0, total))  # already normalized by probs
    except Exception:
        return None


def _vader_score(text: str) -> Optional[float]:
    """
    VADER compound score already in [-1, 1].
    """
    if not text or not _vader:
        return None
    if _vader is False:
        return None
    try:
        score = _vader.polarity_scores(text[:5000])["compound"]  # type: ignore
        return float(score)
    except Exception:
        return None


def get_combined_sentiment(text: Optional[str]) -> float:
    """
    Average of available engines (FinBERT, VADER). If neither available or no text, return 0.0.
    """
    if not text:
        return 0.0

    _ensure_engines()

    scores = []
    fb = _finbert_score(text)
    if fb is not None:
        scores.append(fb)
    vd = _vader_score(text)
    if vd is not None:
        scores.append(vd)

    if not scores:
        return 0.0

    # Simple average; could weight if you prefer
    return float(sum(scores) / len(scores))


# === Public API ===

def get_sentiment(ticker: str) -> float:
    """
    Retrieve cached sentiment or compute it, caching result in Redis.
    Cache key: {USER_ID}:SENTIMENT_SCORE:{ticker}
    """
    try:
        cache_key = redis_key("SENTIMENT_SCORE", ticker, user_id=config.USER_ID)

        cached = redis_cache.get(cache_key)
        if cached is not None:
            try:
                return float(cached)
            except Exception:
                # Cache contained a non-float; recompute below.
                pass

        # If sentiment features are disabled, store neutral and return
        if not is_sentiment_enabled():
            score = 0.0
            redis_cache.set(cache_key, score, ttl_seconds=1800)
            trading_state.sentiment_cache[ticker] = {
                "score": score,
                "timestamp": datetime.now(),
                "headline_summary": "sentiment disabled",
            }
            deduped_log("info", f"📰 {ticker} Sentiment: {score:.2f} (disabled)")
            return score

        # Compose text corpus and score
        text = fetch_reddit_and_news(ticker)
        score = float(get_combined_sentiment(text))

        # Cache for 30 minutes
        redis_cache.set(cache_key, score, ttl_seconds=1800)

        # Also keep a tiny in-memory snapshot for the UI
        trading_state.sentiment_cache[ticker] = {
            "score": score,
            "timestamp": datetime.now(),
            "headline_summary": (text or "")[:250],
        }

        deduped_log("info", f"📰 {ticker} Sentiment: {score:.2f}")
        return score

    except Exception:
        logger.error(f"❌ get_sentiment failed for {ticker}: {traceback.format_exc()}")
        return 0.0
