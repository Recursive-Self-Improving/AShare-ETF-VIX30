"""Only declared runtime files and published products may enter the offline download."""
import filecmp, lzma, shutil
from pathlib import Path
from zipfile import ZIP_DEFLATED, ZIP_STORED, ZipFile, ZipInfo
from .files import gzip_writer, storage_path, temporary_output
from .markets import COVERAGE_MARKETS, ETFS, LISTED, REPORTS, chain_name, coverage_path, ledger_name

BUNDLE = 'etf_volatility_bundle.zip'
ENTRIES = (
    'README.md', 'ho_vix30.py', 'fetch_chinext.py', 'fetch_sse_etf.py', 'etf_vix30.py',
    'qvix.py', 'qvix_snapshots.py', 'qvix_compare.py', 'vix_reports.py', 'vix_chart.js', 'update_vix30.py',
    'vix30/reports/chart.css.in', 'vix30/__init__.py', 'vix30/calculations/__init__.py',
    'vix30/calculations/etf.py', 'vix30/calculations/ho.py', 'vix30/calculations/variance.py',
    'vix30/chains.py', 'vix30/files.py', 'vix30/history.py', 'vix30/markets.py', 'vix30/publication.py',
    'vix30/progress.py', 'vix30/references.py', 'vix30/reports/__init__.py', 'vix30/reports/charts.py',
    'vix30/reports/comparison.py', 'vix30/reports/ledgers.py', 'vix30/snapshots.py',
    'vix30/sources/__init__.py', 'vix30/sources/cffex.py', 'vix30/sources/shibor.py',
    'vix30/sources/sse.py', 'vix30/sources/sse_chain.py', 'vix30/sources/szse.py', 'vix30/sources/tdx.py',
)
# These are download names. The checkout stores the same chain CSVs in XZ.
PRODUCTS = (*(ledger_name(m) for m in LISTED), *(chain_name(m) for m in ETFS),
            *(coverage_path(Path(chain_name(m))).name for m in COVERAGE_MARKETS), *REPORTS)

def source_files(root, sources=ENTRIES):
    root = root.resolve()
    for name in sources:
        path = root / name
        if path.resolve() != path: raise ValueError(f'Linked bundle source: {name}')
        if not path.is_file(): raise FileNotFoundError(path)
    return sources

def _write_member(bundle, name, path):
    info = ZipInfo(name)  # Fixed timestamps make repeated builds byte-identical.
    info.compress_type = ZIP_STORED if name.endswith('.gz') else ZIP_DEFLATED
    with bundle.open(info, 'w') as dest:
        if path.suffix == '.xz' and name.endswith('.gz'):
            with lzma.open(path, 'rb') as source, gzip_writer(dest) as out:
                try:
                    shutil.copyfileobj(source, out)
                except (lzma.LZMAError, EOFError) as exc:
                    raise lzma.LZMAError(f'{path.name}: {exc}') from exc
                out.flush()  # Match the text writer's sync flush before closing gzip.
        else:
            with path.open('rb') as source:
                shutil.copyfileobj(source, dest)

def build_bundle(root, stage, sources):
    files = {name: root / name for name in source_files(root, sources)}
    for name in PRODUCTS:
        path = storage_path(stage / name)
        if not path.is_file():
            path = storage_path(root / name)
        if path.is_symlink():
            raise ValueError(f'Linked bundle product: {path.name}')
        if path.is_file(): files[name] = path
    with temporary_output(stage / BUNDLE) as tmp, ZipFile(tmp, 'w') as bundle:
        for name, path in files.items():
            _write_member(bundle, name, path)

def install(root, stage, *, include_bundle=True):
    names = (*PRODUCTS, BUNDLE) if include_bundle else PRODUCTS
    for name in names:
        path = storage_path(stage / name)
        dest = root / path.name
        if not path.is_file() or dest.is_file() and filecmp.cmp(path, dest, shallow=False):
            continue
        if dest.is_file(): shutil.copymode(dest, path)
        path.replace(dest)
