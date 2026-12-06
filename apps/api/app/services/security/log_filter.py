"""Redact authentication values before logging handlers format a record."""
import logging
import re
import traceback

_PATTERNS = (
    (re.compile(r"(?:sk-|AIza)[A-Za-z0-9_-]+"), "[REDACTED_KEY]"),
    (re.compile(r"(?i)(Bearer\s+)[^\s\"',;}\])]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)((?:x-api-key|x-goog-api-key|authorization|api[_-]?key)['\"]?\s*[:=]\s*['\"]?(?:Bearer\s+)?)[^\s\"',;}\])&]+"), r"\1[REDACTED]"),
    (re.compile(r"(?i)([?&](?:api_key|key)=)[^&\s'\"]+"), r"\1[REDACTED]"),
)


def redact_sensitive_text(text, extra_secrets=()):
    for value in extra_secrets:
        if value:
            text = text.replace(value, "[REDACTED_KEY]")
    for pattern, replacement in _PATTERNS:
        text = pattern.sub(replacement, text)
    return text


class SensitiveDataLogFilter(logging.Filter):
    def filter(self, record):
        # Uvicorn's access formatter needs the tuple to derive its display fields.
        if record.name == "uvicorn.access" and isinstance(record.args, tuple) and len(record.args) == 5:
            record.args = tuple(redact_sensitive_text(arg) if isinstance(arg, str) else arg for arg in record.args)
        else:
            record.msg = redact_sensitive_text(record.getMessage())
            record.args = None
        if record.exc_info:
            record.exc_text = "".join(traceback.format_exception(*record.exc_info)).rstrip()
            record.exc_info = None
        if record.exc_text:
            record.exc_text = redact_sensitive_text(record.exc_text)
        if record.stack_info:
            record.stack_info = redact_sensitive_text(record.stack_info)
        return True


_FILTER = SensitiveDataLogFilter()


def install_log_redaction_filter():
    factory = logging.getLogRecordFactory()
    if not getattr(factory, "_stocklab_redaction", False):
        def redact_record(*args, **kwargs):
            record = factory(*args, **kwargs)
            _FILTER.filter(record)
            return record

        redact_record._stocklab_redaction = True
        logging.setLogRecordFactory(redact_record)
    return _FILTER
