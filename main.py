import argparse
import http.client
import sys

from app.config import Config
from app.logging_config import configure_logging
from app.max_api import MaxAPI, MaxAPIError
from app.max_bot import run


def main() -> int:
    parser = argparse.ArgumentParser(description="Бот учебного расписания для МАКС")
    parser.add_argument(
        "--register-webhook",
        action="store_true",
        help="зарегистрировать настроенный вебхук в МАКС",
    )
    args = parser.parse_args()
    try:
        config = Config.from_env()
        if args.register_webhook and not config.webhook_url:
            raise ValueError("Set MAX_WEBHOOK_URL and MAX_WEBHOOK_SECRET")
    except ValueError as error:
        print(f"Ошибка конфигурации: {error}", file=sys.stderr)
        return 1

    if args.register_webhook:
        try:
            MaxAPI(config.token).register_webhook(
                config.webhook_url, config.webhook_secret
            )
        except (
            MaxAPIError,
            OSError,
            http.client.HTTPException,
            TypeError,
            ValueError,
        ) as error:
            message = (
                str(error) if isinstance(error, MaxAPIError) else type(error).__name__
            )
            print(f"Не удалось зарегистрировать вебхук: {message}", file=sys.stderr)
            return 1
        print("Вебхук зарегистрирован в МАКС.")
        return 0

    configure_logging(config.data_dir, config.log_level)
    try:
        run(config)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
