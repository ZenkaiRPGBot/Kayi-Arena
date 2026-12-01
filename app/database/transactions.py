"""Explicit Mongo transaction boundary; no nontransactional fallback."""
from __future__ import annotations

from typing import Any, Callable, TypeVar
from functools import wraps

T = TypeVar("T")


def transactional_method(method: Callable[..., T]) -> Callable[..., T]:
    """Keep a repository method's validation reads and writes in one transaction."""
    @wraps(method)
    def call(self: Any, *args: Any, **kwargs: Any) -> T:
        return self.atomic_operation(lambda view: method(view, *args, **kwargs))
    return call


class SessionDatabase:
    """Operation-local view, so concurrent callers never share session state."""
    def __init__(self, database: Any, session: Any) -> None:
        self.database = database
        self.session = session
        self.rollback_only = False

    def __getitem__(self, name: str) -> Any:
        collection = self.database[name]
        session = self.session

        class SessionCollection:
            def __getattr__(self, name: str) -> Any:
                method = getattr(collection, name)
                if not callable(method):
                    return method
                def call(*args: Any, **kwargs: Any) -> Any:
                    return method(*args, **kwargs, session=session)
                return call
        return SessionCollection()


def mongo_transaction(database: Any, operation: Callable[[SessionDatabase], T]) -> T:
    """Run retryable database-only work without external side effects.

    The driver may run the callback again. Nested calls share the same session
    and have no savepoints. Failure in a nested call prevents the outer commit
    even when the outer callback catches the exception.
    """
    from pymongo.read_concern import ReadConcern
    from pymongo.read_preferences import ReadPreference
    from pymongo.write_concern import WriteConcern
    if isinstance(database, SessionDatabase):
        try:
            return operation(database)
        except BaseException:
            database.rollback_only = True
            raise
    # Only real drivers or explicitly injected test clients may supply sessions.
    client = database.client
    def run(active: Any) -> T:
        view = SessionDatabase(database, active)
        result = operation(view)
        if view.rollback_only:
            raise RuntimeError("A nested operation failed; the entire Mongo transaction was aborted")
        return result
    with client.start_session() as session:
        return session.with_transaction(
            run,
            read_concern=ReadConcern("snapshot"),
            write_concern=WriteConcern("majority", wtimeout=10000),
            read_preference=ReadPreference.PRIMARY,
            max_commit_time_ms=10000,
        )
