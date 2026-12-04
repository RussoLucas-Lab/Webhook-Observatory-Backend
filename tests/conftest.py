import os

# `app.main` builds an application at import time, so settings must be loadable before any test
# module imports it. The placeholder points at a closed port: nothing can be touched by accident.
os.environ.setdefault("DATABASE_URL", "postgresql+asyncpg://test:test@127.0.0.1:1/test")
