import logging
import os

logging.basicConfig(
    level=os.getenv("LOGLEVEL", "INFO").upper(),
    format="%(asctime)s %(levelname)s %(name)s - %(message)s",
)
logging.getLogger("pytds").setLevel(logging.WARNING)  # at INFO it writes the text of every query


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
