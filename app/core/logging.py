"""Application logging setup."""

import logging
import logging.config

# Attributes Python puts on every log record. Anything else on a record was
# supplied by our code through ``extra`` and should be printed as key=value.
_STANDARD_RECORD_FIELDS = frozenset(vars(logging.makeLogRecord({}))) | {
    "message",
    "asctime",
    "color_message",  # Added by Uvicorn for its own coloured output.
}


# Formats log records as one readable line followed by key=value details.
class KeyValueFormatter(logging.Formatter):
    """Log formatter that appends ``extra`` values as ``key=value`` pairs."""

    # Builds the text of a single log line.
    def formatMessage(self, record: logging.LogRecord) -> str:
        """Format the main line of a log record.

        Overriding this method instead of ``format`` keeps the standard
        behaviour of printing tracebacks on the lines that follow.

        Args:
            record: The log record to format.

        Returns:
            The formatted line, including any extra details.
        """
        line = super().formatMessage(record)
        details = " ".join(
            f"{key}={value}"
            for key, value in vars(record).items()
            if key not in _STANDARD_RECORD_FIELDS
        )
        return f"{line} | {details}" if details else line


# Applies one consistent log format to the application and to Uvicorn.
def configure_logging(log_level: str) -> None:
    """Configure logging for the whole process.

    Args:
        log_level: Lowest level to output, for example ``"INFO"``.

    Returns:
        None.
    """
    # Uvicorn installs its own handlers. Removing them and letting records
    # propagate to the root logger gives every line the same format.
    use_root_handler = {"handlers": [], "propagate": True}
    # With "--no-access-log", Uvicorn leaves this logger without any destination. It
    # must stay like that: in production, Nginx already writes one line for each
    # request.
    access = logging.getLogger("uvicorn.access")
    has_access_log = bool(access.handlers) or access.propagate

    logging.config.dictConfig(
        {
            "version": 1,
            "disable_existing_loggers": False,
            "formatters": {
                "key_value": {
                    "()": KeyValueFormatter,
                    "format": "%(asctime)s | %(levelname)-8s | %(name)s | %(message)s",
                }
            },
            "handlers": {
                "console": {
                    "class": "logging.StreamHandler",
                    "formatter": "key_value",
                }
            },
            "root": {"handlers": ["console"], "level": log_level},
            "loggers": {
                "uvicorn": use_root_handler,
                "uvicorn.error": use_root_handler,
                "uvicorn.access": {"handlers": [], "propagate": has_access_log},
            },
        }
    )
