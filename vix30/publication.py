"""Explicit public artifact list, reproducible offline download and staged file installation."""
import filecmp
import shutil
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from .markets import COVERAGE_MARKETS, ETFS, LISTED, REPORTS, chain_name, coverage_path, ledger_name

BUNDLE = 'etf_volatility_bundle.zip'
# Keep the offline runtime explicit. An extracted download has no Git index, and
# the source tree may contain private modules alongside the published ones.
ENTRIES = (
    'README.md', 'ho_vix30.py', 'fetch_chinext.py', 'fetch_sse_etf.py', 'etf_vix30.py',
    'qvix.py', 'qvix_snapshots.py', 'qvix_compare.py', 'vix_reports.py', 'vix_chart.js', 'update_vix30.py',
    'vix30/reports/chart.css.in',
    'vix30/__init__.py',
    'vix30/calculations/__init__.py',
    'vix30/calculations/etf.py',
    'vix30/calculations/ho.py',
    'vix30/calculations/variance.py',
    'vix30/chains.py',
    'vix30/files.py',
    'vix30/history.py',
    'vix30/markets.py',
    'vix30/publication.py',
    'vix30/references.py',
    'vix30/reports/__init__.py',
    'vix30/reports/charts.py',
    'vix30/reports/comparison.py',
    'vix30/reports/ledgers.py',
    'vix30/snapshots.py',
    'vix30/sources/__init__.py',
    'vix30/sources/cffex.py',
    'vix30/sources/shibor.py',
    'vix30/sources/sse.py',
    'vix30/sources/sse_chain.py',
    'vix30/sources/szse.py',
    'vix30/sources/tdx.py',
)
PRODUCTS = (
    *(ledger_name(m) for m in LISTED),
    *(chain_name(m) for m in ETFS),
    *(coverage_path(Path(chain_name(m))).name for m in COVERAGE_MARKETS),
    *REPORTS,
)


def source_files(root: Path, sources: tuple[str, ...] = ENTRIES) -> tuple[str, ...]:
    """Check all required sources before opening the ZIP, including package directories."""
    root = root.resolve()
    for name in sources:
        path = root / name
        if path.resolve() != path:
            raise ValueError(f'Linked bundle source: {name}')
        if not path.is_file():
            raise FileNotFoundError(path)
    return sources


def build_bundle(root: Path, stage: Path, sources: tuple[str, ...]) -> None:
    files = {name: root / name for name in source_files(root, sources)}
    for name in PRODUCTS:
        path = stage / name if (stage / name).is_file() else root / name
        if path.is_file():  # A fresh installation may have unpublished markets.
            files[name] = path

    with ZipFile(stage / BUNDLE, 'w') as bundle:
        for name, path in files.items():
            info = ZipInfo(name)  # Fixed timestamps keep repeated downloads byte-identical.
            info.compress_type = ZIP_STORED if name.endswith('.gz') else ZIP_DEFLATED
            with path.open('rb') as source, bundle.open(info, 'w') as dest:
                shutil.copyfileobj(source, dest)


def install(root: Path, stage: Path) -> None:
    """Install only completed products. Each replacement is atomic, with the ZIP installed last."""
    for name in (*PRODUCTS, BUNDLE):
        path, dest = stage / name, root / name
        if not path.is_file():
            continue
        if dest.is_file():
            if filecmp.cmp(path, dest, shallow=False):
                continue
            shutil.copymode(dest, path)
        path.replace(dest)
