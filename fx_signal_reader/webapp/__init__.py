"""Static Telegram Mini App generator for 1M / 3M / 6M VIX regime span charts."""

from fx_signal_reader.webapp.regime_chart import (
    build_regime_pages_site,
    classify_vix_regime,
    compute_regime_spans,
    compute_regime_spans_for_windows,
    fetch_vix_history,
)

__all__ = [
    "build_regime_pages_site",
    "classify_vix_regime",
    "compute_regime_spans",
    "compute_regime_spans_for_windows",
    "fetch_vix_history",
]
