from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker, DeclarativeBase
from .config import settings

is_sqlite = settings.database_url.strip().lower().startswith("sqlite")
if settings.app_env.strip().lower() == "production" and is_sqlite:
    raise RuntimeError(
        "Refusing to run with local SQLite when APP_ENV=production. "
        "Configure DATABASE_URL with your cloud MySQL / TiDB Cloud connection string."
    )

connect_args = {"check_same_thread": False} if is_sqlite else {}
engine_kwargs = {"pool_pre_ping": True, "connect_args": connect_args}
if not is_sqlite:
    engine_kwargs["pool_recycle"] = 280

engine = create_engine(settings.database_url, **engine_kwargs)
SessionLocal = sessionmaker(bind=engine, autoflush=False, autocommit=False)
class Base(DeclarativeBase): pass
def get_db():
    db = SessionLocal()
    try: yield db
    finally: db.close()
