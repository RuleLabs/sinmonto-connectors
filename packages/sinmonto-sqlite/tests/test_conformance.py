"""The shared conformance suite, run on sinmonto's in-memory stores and on
the SQLite stores."""

from __future__ import annotations

import os
import shutil
import sqlite3
import tempfile
import unittest
from typing import Any

import _support  # noqa: F401  (makes sinmonto_conformance importable)
from sinmonto import InMemoryContextStore, InMemoryFactStore
from sinmonto_conformance import ContextStoreConformance, FactStoreConformance

from sinmonto_sqlite import SQLiteContextStore, SQLiteFactStore


class InMemoryContextStoreConformance(ContextStoreConformance, unittest.TestCase):
    capabilities = frozenset()

    def make_context_store(self, **options: Any) -> InMemoryContextStore:
        if options:
            raise AssertionError(f"unsupported options: {options}")
        return InMemoryContextStore()


class InMemoryFactStoreConformance(FactStoreConformance, unittest.TestCase):
    # every operation of the in-memory fact store holds its lock
    capabilities = frozenset({"thread_safe_facts"})

    def make_fact_store(self, **options: Any) -> InMemoryFactStore:
        return InMemoryFactStore(**options)


class _SQLiteFixture:
    """A temporary database file per test, and every store opened on it."""

    def setUp(self) -> None:  # noqa: D401
        self._dir = tempfile.mkdtemp(prefix="sinmonto-sqlite-")
        self.db_path = os.path.join(self._dir, "store.db")
        self._stores: list[Any] = []

    def tearDown(self) -> None:
        for store in self._stores:
            store.close()
        shutil.rmtree(self._dir, ignore_errors=True)

    def _track(self, store: Any) -> Any:
        self._stores.append(store)
        return store

    def _drop_tables(self) -> None:
        conn = sqlite3.connect(self.db_path)
        conn.executescript(
            "DROP TABLE sinmonto_contexts; DROP TABLE sinmonto_facts; "
            "DROP TABLE sinmonto_fact_counts;"
        )
        conn.close()


SQLITE_CAPABILITIES = frozenset({
    "persistent", "namespace", "backend_errors", "max_age", "thread_safe_facts",
    "multiprocess",
})


class SQLiteContextStoreConformance(_SQLiteFixture, ContextStoreConformance,
                                    unittest.TestCase):
    capabilities = SQLITE_CAPABILITIES

    def make_context_store(self, **options: Any) -> SQLiteContextStore:
        return self._track(SQLiteContextStore(self.db_path, **options))

    def reopen_context_store(self, store: SQLiteContextStore) -> SQLiteContextStore:
        store.close()
        return self.make_context_store(namespace=store.namespace)

    def make_broken_context_store(self) -> SQLiteContextStore:
        store = self.make_context_store()
        self._drop_tables()
        return store

    def process_factory(self) -> tuple:
        return SQLiteContextStore, (self.db_path,), {}


class SQLiteFactStoreConformance(_SQLiteFixture, FactStoreConformance,
                                 unittest.TestCase):
    capabilities = SQLITE_CAPABILITIES

    def make_fact_store(self, **options: Any) -> SQLiteFactStore:
        return self._track(SQLiteFactStore(self.db_path, **options))

    def reopen_fact_store(self, store: SQLiteFactStore) -> SQLiteFactStore:
        store.close()
        return self.make_fact_store(namespace=store.namespace)

    def make_broken_fact_store(self) -> SQLiteFactStore:
        store = self.make_fact_store()
        self._drop_tables()
        return store

    def process_factory(self) -> tuple:
        return SQLiteFactStore, (self.db_path,), {}


class SQLiteDeleteJournalConformance(_SQLiteFixture, ContextStoreConformance,
                                     unittest.TestCase):
    """The context contract also holds with journal_mode="delete"."""

    capabilities = SQLITE_CAPABILITIES

    def make_context_store(self, **options: Any) -> SQLiteContextStore:
        return self._track(SQLiteContextStore(self.db_path, journal_mode="delete",
                                              **options))

    def reopen_context_store(self, store: SQLiteContextStore) -> SQLiteContextStore:
        store.close()
        return self.make_context_store(namespace=store.namespace)

    def make_broken_context_store(self) -> SQLiteContextStore:
        store = self.make_context_store()
        self._drop_tables()
        return store

    def process_factory(self) -> tuple:
        return SQLiteContextStore, (self.db_path,), {"journal_mode": "delete"}


if __name__ == "__main__":
    unittest.main()
