from importlib.metadata import PackageNotFoundError, version

try:
    __version__ = version('agesci-tool-bilancio-mcp')
except PackageNotFoundError:  # eseguito senza installazione
    __version__ = '0.0.0'
