import os

# Must run before the app is imported, so every test module uses the same settings.
os.environ["DATABASE_URL"] = "sqlite+aiosqlite:///./test.db"
os.environ["REDIS_URL"] = "memory://"
os.environ["ADMIN_EMAIL"] = "admin@test.com"
os.environ["ADMIN_PASSWORD"] = "adminpass123"

# Start each test session with a fresh database file. The file is shared by all test modules,
# so nothing may delete it while the session is running (Windows locks files that are in use).
if os.path.exists("test.db"):
    os.remove("test.db")