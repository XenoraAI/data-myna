# PyInstaller: a folder with the engine and everything it needs (npm run build:engine).
from PyInstaller.utils.hooks import collect_submodules

a = Analysis(
    ["src/run.py"], pathex=["src"],
    # imported by name at run time
    hiddenimports=["main", *collect_submodules("adapters"), *collect_submodules("sqlglot"), "forecast.forecaster", "psycopg_binary", "openpyxl", "dns", "openai", "anthropic"],
    excludes=["tkinter", "matplotlib", "IPython", "pytest", "pyarrow", "PIL"],
)
pyz = PYZ(a.pure)
exe = EXE(pyz, a.scripts, exclude_binaries=True, name="datamyna-engine", console=True)
COLLECT(exe, a.binaries, a.datas, name="datamyna-engine")
