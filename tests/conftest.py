import os

# Must run before the app is imported, so every test module uses the same settings.
os.environ["DATABASE_URL"] = os.environ.get("TEST_DATABASE_URL", "sqlite+aiosqlite:///./test.db")
os.environ["REDIS_URL"] = "memory://"
os.environ["ADMIN_EMAIL"] = "admin@test.com"
os.environ["ADMIN_PASSWORD"] = "adminpass123"
os.environ["ENABLE_EVAL"] = "true"

# Start each test session with a fresh database file. The file is shared by all test modules,
# so nothing may delete it while the session is running (Windows locks files that are in use).
for leftover in ("test.db", "test.db-wal", "test.db-shm"):
    if os.path.exists(leftover):
        os.remove(leftover)