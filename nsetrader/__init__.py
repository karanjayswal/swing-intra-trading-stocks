"""nsetrader: an NSE (India) stock finder for intraday and swing trades.

Standard library only (Python 3.9+). The contract every module follows is docs/DESIGN.md.

    PROJECT_ROOT   the folder that holds nsetrader/ (cacert.pem, .cache/ and trader/ live there)
    DATA_DIR       nsetrader/data/ (bundled holiday list, NIFTY lists, tick sizes, charges)
    DISCLAIMER     the not-investment-advice note every user-facing result carries
"""

import os

__version__ = "0.1.0"

PROJECT_ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DATA_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "data")

DISCLAIMER = ("Educational tool, not investment advice. Not a SEBI-registered adviser. Data is delayed "
              "and unofficial. Probabilities are simulations from past prices, not promises.")

__all__ = ["__version__", "PROJECT_ROOT", "DATA_DIR", "DISCLAIMER"]
