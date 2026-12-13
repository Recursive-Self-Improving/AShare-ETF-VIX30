"""Market identities, listing dates and stable external file contracts."""
from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from pathlib import Path
from typing import Literal


@dataclass(frozen=True)
class ETF:
    name: str
    listed: date
    exchange: Literal['SSE', 'SZSE']
    risk_symbol: str | None = None
    # Keep diagnostics when the archive has a session but its SSE strip fails verification.
    include_unverified: bool = False
    coverage: bool = False


# Insertion order is the historical CLI/update order. CSV and chart order are distinct.
ETFS = {
    '159915': ETF('创业板 ETF', date(2022, 9, 19), 'SZSE', coverage=True),
    '510050': ETF('上证50ETF', date(2015, 2, 9), 'SSE', '50ETF', include_unverified=True),
    '588000': ETF('科创50ETF', date(2023, 6, 5), 'SSE', '科创50'),
}
LISTING_DATES = {code: spec.listed for code, spec in ETFS.items()}
HO_LISTED = date(2022, 12, 19)
LISTED = {'ho': HO_LISTED, **LISTING_DATES}
ETF_MARKETS = ('510050', '159915', '588000')
COVERAGE_MARKETS = tuple(code for code in ETF_MARKETS if ETFS[code].coverage)
CHART_MARKETS = {code: ETFS[code].name for code in ('510050', '588000', '159915')}

CHAIN_FIELDS = ('trade_date', 'expiry', 'strike', 'cp', 'settle', 'contract_code', 'close')
COVERAGE_FIELDS = ('trade_date', 'expiry', 'listed_standard_contracts')
ETF_READINGS = ('qvix_estimate_pct', 'legacy_vix30_pct')
HO_FIXED = ('vix30_pct', 'near_atm_iv30_pct')
HO_NEAREST = ('nearest_term_vix_pct', 'nearest_term_atm_iv_pct')
HO_READINGS = HO_FIXED + HO_NEAREST
TERM_FIELDS = ('short_expiry', 'long_expiry', 'short_strikes', 'long_strikes', 'shibor_1m_pct')
DAILY_FIELDS = ('etf', 'trade_date', *ETF_READINGS, 'status', *TERM_FIELDS,
                'standard_contracts', 'missing_in_used_terms')
HO_FIELDS = ('trade_date', *HO_FIXED, 'status', *HO_NEAREST, 'nearest_dte', *TERM_FIELDS)

COMPARISON_CSV = 'three_markets_vix30.csv'
ETF_PAGE = 'three_markets_vix30.html'
HO_PAGE = 'ho_vix30.html'
REPORTS = (COMPARISON_CSV, ETF_PAGE, HO_PAGE)


def ledger_name(market: str) -> str:
    return f'{market}_vix30_daily.csv'


def chain_name(etf: str) -> str:
    return f'{etf}_chain.csv.gz'


def coverage_path(chain_path: Path) -> Path:
    return chain_path.with_name(chain_path.name.removesuffix('.gz').removesuffix('.csv') + '_coverage.csv')
