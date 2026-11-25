"""Compatibility alias; implementation lives in protocols.session."""
import importlib, sys
if __name__ == "__main__":
    importlib.import_module("trustrsi.protocols.session").main()
else:
    sys.modules[__name__] = importlib.import_module("trustrsi.protocols.session")
