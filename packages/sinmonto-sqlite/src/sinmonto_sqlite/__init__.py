"""sinmonto-sqlite: durable SQLite stores for the sinmonto decision engine.

Standard library only (``sqlite3``). Public names:

- ``SQLiteContextStore``: a ``sinmonto.ContextStore``;
- ``SQLiteFactStore``: a ``sinmonto.FactStore``;
- ``UnsupportedValueError``: a value whose type cannot be stored;
- ``SUPPORTED_TYPES``: the types that can be stored;
- ``SCHEMA_VERSION``: the version of the tables and stored encoding.
"""

from ._codec import SUPPORTED_TYPES
from ._errors import UnsupportedValueError
from ._stores import SCHEMA_VERSION, SQLiteContextStore, SQLiteFactStore

__version__ = "0.1.0"

__all__ = [
    "__version__",
    "SCHEMA_VERSION",
    "SUPPORTED_TYPES",
    "SQLiteContextStore",
    "SQLiteFactStore",
    "UnsupportedValueError",
]
