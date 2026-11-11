import logging
import multiprocessing
from pathlib import Path


_LOG_FILES = {
    "decoding_filtering": "decoding_filtering.log",
    "simulation": "simulation.log",
}

# decoding_filtering stays at INFO: at DEBUG the region filter writes one line
# per record (millions per file), which made decoding ~4x slower.
_LOG_LEVELS = {
    "decoding_filtering": logging.INFO,
    "simulation": logging.DEBUG,
}


def get_project_logger(channel: str) -> logging.Logger:
    if channel not in _LOG_FILES:
        raise ValueError(f"Unknown logging channel: {channel}")

    logger = logging.getLogger(f"asterix_decoder.{channel}")
    logger.setLevel(_LOG_LEVELS[channel])
    logger.propagate = False

    log_path = Path(__file__).resolve().parent / _LOG_FILES[channel]
    log_path_string = str(log_path)
    if not any(
        getattr(handler, "baseFilename", None) == log_path_string
        for handler in logger.handlers
    ):
        # Every run starts with an empty log: the main process empties the file
        # once, when the logger is created. The decoding worker processes
        # re-import this module (spawn on Windows), so they must not empty it
        # again. All processes then write in append mode, so each line goes to
        # the current end of the file (opening it with "w" would make every
        # process write at its own offset and overwrite the others' lines).
        # (parent_process() is still None while a spawned worker imports its
        # modules, but the process name is already set, so check the name.)
        if multiprocessing.current_process().name == "MainProcess":
            log_path.write_bytes(b"")
        handler = logging.FileHandler(log_path, mode="a", encoding="utf-8", delay=True)
        handler.setLevel(logging.DEBUG)
        handler.setFormatter(
            logging.Formatter("%(asctime)s %(levelname)s %(message)s")
        )
        logger.addHandler(handler)

    return logger
