from app.config import Settings
from app.postgres import PostgresRepository

if __name__ == "__main__":
    settings = Settings()
    url = settings.database_url_unpooled.get_secret_value() or settings.database_url.get_secret_value()
    if not url:
        raise SystemExit("DATABASE_URL отсутствует; миграция не выполнена")
    PostgresRepository(url).migrate()
    print("Database schema ready")
