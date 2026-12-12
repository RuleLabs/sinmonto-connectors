"""sinmonto-sqlite: durable SQLite stores for the sinmonto decision engine.

Standard library only (``sqlite3``). Public names:

- ``SQLiteContextStore``: a ``sinmonto.ContextStore``;
- ``SQLiteFactStore``: a ``sinmonto.FactStore``;
- ``verify`` and ``UnreadableRow``: list the stored rows that cannot be read
  back (``python -m sinmonto_sqlite verify PATH``);
- ``SCHEMA_VERSION``: the version of the tables and stored encoding.

Values are stored with ``sinmonto.codec`` (canonical format 1): every value
of the sinmonto value universe is stored and read back exactly.
"""

from ._stores import SCHEMA_VERSION, SQLiteContextStore, SQLiteFactStore
from ._verify import UnreadableRow, verify

__version__ = "0.2.0"

__all__ = [
    "__version__",
    "SCHEMA_VERSION",
    "SQLiteContextStore",
    "SQLiteFactStore",
    "UnreadableRow",
    "verify",
]
