import logging
from pathlib import Path


_LOG_FILES = {
    "decoding_filtering": "decoding_filtering.log",
    "simulation": "simulation.log",
}


def get_project_logger(channel: str) -> logging.Logger:
    if channel not in _LOG_FILES:
        raise ValueError(f"Unknown logging channel: {channel}")

    logger = logging.getLogger(f"asterix_decoder.{channel}")
    logger.setLevel(logging.DEBUG)
    logger.propagate = False

    log_path = Path(__file__).resolve().parent / _LOG_FILES[channel]
    log_path_string = str(log_path)
    if not any(
        getattr(handler, "baseFilename", None) == log_path_string
        for handler in logger.handlers
    ):
        handler = logging.FileHandler(log_path, encoding="utf-8", delay=True)
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        )
        logger.addHandler(handler)

    return logger
