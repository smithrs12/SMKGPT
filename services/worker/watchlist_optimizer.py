# services/worker/watchlist_optimizer.py

from collections import defaultdict
from datetime import datetime
from typing import List, Tuple

import pandas as pd

from common.trading_state import trading_state
from common.config import config
from common.utils.logger import logger, deduped_log
from common.execution_manager import get_sector_for_ticker  # make sure this exists
from common.utils.redis_cache import get_enhanced_data
from common import api_manager  # exposes api_manager.api and safe_api_call
from common.model_training import ensemble_model  # DualHorizonEnsembleModel instance


def _score_with_ensemble(df: pd.DataFrame) -> float:
    """
    Produce a single probability score using the trained short-term ensemble.
    Falls back to 0.5 if models/scaler aren't ready.
    """
    try:
        if not hasattr(ensemble_model, "short_term_models") or not ensemble_model.short_term_models:
            return 0.5
        if not hasattr(ensemble_model, "scaler_short") or ensemble_model.scaler_short is None:
            return 0.5

        # Extract features using the model's own extractor
        if not hasattr(ensemble_model, "extract_features"):
            return 0.5

        feats = ensemble_model.extract_features(df)
        if feats is None or feats.empty:
            return 0.5

        # Use last row features, scale, then average proba across short-term models
        X_last = feats.tail(1)
        X_scaled = ensemble_model.scaler_short.transform(X_last)

        preds = []
        for name, model in ensemble_model.short_term_models.items():
            try:
                p = float(model.predict_proba(X_scaled)[0, 1])
                preds.append(p)
            except Exception as e:
                logger.debug(f"Short-term model '{name}' prediction failed: {e}")

        if not preds:
            return 0.5
        return float(sum(preds) / len(preds))
    except Exception as e:
        logger.debug(f"Ensemble scoring failed: {e}")
        return 0.5


def _list_tradable_symbols() -> List[str]:
    """
    Pull all tradable active symbols from Alpaca.
    """
    try:
        if not getattr(api_manager, "api", None):
            logger.warning("No Alpaca client available in api_manager.api")
            return []
        assets = api_manager.safe_api_call(api_manager.api.list_assets) or []
        return [a.symbol for a in assets if getattr(a, "tradable", False) and getattr(a, "status", "") == "active"]
    except Exception as e:
        logger.warning(f"Failed to list assets: {e}")
        return []


def optimize_watchlist(user_id: str = None) -> List[str]:
    """
    Dynamically selects a sector-balanced, performance-prioritized watchlist.
    Filters by price, liquidity, and spread; scores with your ensemble.
    """
    uid = user_id or getattr(config, "USER_ID", "default_user")

    try:
        tradable = _list_tradable_symbols()
        if not tradable:
            deduped_log("warn", "⚠️ No tradable tickers found from Alpaca")
            return []

        # Determine an affordability ceiling
        try:
            acct = api_manager.safe_api_call(api_manager.api.get_account)
            equity = float(acct.equity) if acct else 0.0
            max_affordable_price = equity * float(getattr(config, "KELLY_MULTIPLIER", 0.05) or 0.05)
        except Exception as e:
            logger.debug(f"Affordability check failed: {e}")
            max_affordable_price = float("inf")

        # --- Filter pass ---
        filtered: List[str] = []
        min_price = float(getattr(config, "MIN_PRICE", 2.0))
        max_price = float(getattr(config, "MAX_PRICE", 2000.0))
        min_avg_vol = float(getattr(config, "MIN_AVG_VOLUME", 200000))
        max_spread = float(getattr(config, "MAX_SPREAD", 0.03))  # 3%

        for symbol in tradable:
            try:
                bars = get_enhanced_data(symbol, limit=10, timeframe="5Min", user_id=uid)

                # SIP handling inside get_enhanced_data: returns None if blocked; skip
                if bars is None or len(bars) < 5:
                    continue

                price = float(bars["close"].iloc[-1])
                avg_vol = float(bars["volume"].mean())
                last_high = float(bars["high"].iloc[-1])
                last_low = float(bars["low"].iloc[-1])
                spread = abs(last_high - last_low) / price if price else 1.0

                if not (min_price <= price <= max_price):
                    continue
                if price > max_affordable_price:
                    continue
                if avg_vol < min_avg_vol:
                    continue
                if spread > max_spread:
                    continue

                filtered.append(symbol)
            except Exception as e:
                logger.debug(f"Filter error {symbol}: {e}")
                continue

        deduped_log("info", f"🔍 Filtered {len(filtered)} tickers from {len(tradable)} total")

        if not filtered:
            return []

        # --- Score pass (ensemble) ---
        scored: List[Tuple[str, float]] = []
        for symbol in filtered:
            try:
                df = get_enhanced_data(symbol, limit=60, timeframe="5Min", user_id=uid)
                if df is None or df.empty:
                    continue
                score = _score_with_ensemble(df)
                scored.append((symbol, score))
            except Exception as e:
                logger.debug(f"Score error {symbol}: {e}")

        scored.sort(key=lambda x: x[1], reverse=True)

        # Take top-N then bucket by sector
        watchlist_limit = int(getattr(config, "WATCHLIST_LIMIT", 20))
        per_sector_limit = int(getattr(config, "MAX_PER_SECTOR_WATCHLIST", 5))

        top_n = scored[:watchlist_limit]
        sector_map = defaultdict(list)
        for symbol, score in top_n:
            try:
                sector = get_sector_for_ticker(symbol) or "Other"
            except Exception:
                sector = "Other"
            sector_map[sector].append((symbol, score))

        final: List[str] = []
        for sector, items in sector_map.items():
            items.sort(key=lambda x: x[1], reverse=True)
            final.extend([sym for sym, _ in items[:per_sector_limit]])

        final = final[:watchlist_limit]
        trading_state.qualified_watchlist = final
        trading_state.last_watchlist_optimization = datetime.now()

        deduped_log("info", f"📋 Optimized watchlist: {len(final)} tickers (≤ ${max_affordable_price:.2f})")
        return final

    except Exception as e:
        logger.error(f"❌ Watchlist optimization failed: {e}")
        return []
