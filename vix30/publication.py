"""Explicit public artifact list, reproducible offline download and staged file installation."""
import filecmp
import shutil
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo

from .markets import COVERAGE_MARKETS, ETFS, LISTED, REPORTS, chain_name, coverage_path, ledger_name

BUNDLE = 'etf_volatility_bundle.zip'
ENTRIES = ('README.md', 'ho_vix30.py', 'fetch_chinext.py', 'fetch_sse_etf.py', 'etf_vix30.py',
           'qvix.py', 'qvix_snapshots.py', 'qvix_compare.py', 'vix_reports.py', 'vix_chart.js', 'update_vix30.py',
           'vix30/reports/chart.css.in')
PRODUCTS = (
    *(ledger_name(m) for m in LISTED),
    *(chain_name(m) for m in ETFS),
    *(coverage_path(Path(chain_name(m))).name for m in COVERAGE_MARKETS),
    *REPORTS,
)


def source_files(root: Path) -> tuple[str, ...]:
    """Include runtime package modules and assets, never caches, tests or local reference data."""
    modules = sorted(p.relative_to(root).as_posix() for p in (root / 'vix30').rglob('*.py')
                     if (p.parent / '__init__.py').is_file())
    return (*ENTRIES, *modules)


def build_bundle(root: Path, stage: Path, sources: tuple[str, ...]) -> None:
    with ZipFile(stage / BUNDLE, 'w') as bundle:
        for name in (*sources, *PRODUCTS):
            path = stage / name if (stage / name).is_file() else root / name
            if not path.is_file() and name not in sources:  # Fresh installation, market not yet published.
                continue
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
