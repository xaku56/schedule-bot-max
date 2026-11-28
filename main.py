import sys

from app.config import Config
from app.logging_config import configure_logging
from app.max_bot import run


def main() -> int:
    try:
        config = Config.from_env()
    except ValueError as error:
        print(f"Ошибка конфигурации: {error}", file=sys.stderr)
        return 1
    configure_logging(config.data_dir, config.log_level)
    try:
        run(config)
    except KeyboardInterrupt:
        pass
    return 0


if __name__ == "__main__":
    sys.exit(main())
