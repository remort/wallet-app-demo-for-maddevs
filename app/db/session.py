import logging
from datetime import datetime, timezone
from functools import wraps

from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine
from sqlalchemy.orm import declarative_base
from starlette.types import ASGIApp, Receive, Scope, Send

from app.config import settings

log = logging.getLogger(__name__)

engine = create_async_engine(settings.DATABASE_URL, echo=False)
AsyncDBSession = async_sessionmaker(engine, expire_on_commit=False)
Base = declarative_base()



def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _find_db_session(args, kwargs) -> AsyncSession:
    candidate = kwargs.get("db_session")
    if isinstance(candidate, AsyncSession):
        return candidate
    for value in (*args, *kwargs.values()):
        candidate = getattr(value, "session", None)
        if isinstance(candidate, AsyncSession):
            return candidate
    raise RuntimeError("managed_db_session requires a session on a dependency/service")


def managed_db_session(func):
    """Wrap operation into a single DB transaction.

    Works for endpoint handlers (session is taken from a service dependency) and
    for service methods (`self.session`). If a transaction is already opened by
    an outer decorator/handler, the operation joins it instead of starting a
    nested transaction.
    """

    @wraps(func)
    async def wrapper(*args, **kwargs):
        db_session = _find_db_session(args, kwargs)
        if db_session.in_transaction():
            return await func(*args, **kwargs)
        async with db_session.begin():
            return await func(*args, **kwargs)

    return wrapper


class DBSessionMiddleware:
    def __init__(self, app: ASGIApp, session_factory: async_sessionmaker[AsyncSession]):
        self.session_factory = session_factory
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope['type'] == 'http':
            scope['db_session'] = self.session_factory()
            try:
                await self.app(scope, receive, send)
            finally:
                db_session = scope.pop('db_session', None)
                if db_session is not None:
                    await db_session.close()
            return
        await self.app(scope, receive, send)
