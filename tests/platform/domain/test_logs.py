import json
import logging

from haatly.platform.adapters.logs import request_id_var
from haatly.platform.public import JsonFormatter, configure_logging, scrub


def record(message: str, **extra: object) -> logging.LogRecord:
    entry = logging.LogRecord("haatly.test", logging.WARNING, __file__, 1, message, (), None)
    for name, value in extra.items():
        setattr(entry, name, value)
    return entry


def test_emails_and_long_tokens_never_reach_the_log() -> None:
    token = "k" * 43
    assert scrub(f"user buyer@example.test sent {token}") == "user [email] sent [redacted]"


def test_each_line_is_json_with_the_request_id() -> None:
    marker = request_id_var.set("req-123")
    try:
        line = JsonFormatter().format(record("hello a@b.example", tag="verify", secret="x"))
    finally:
        request_id_var.reset(marker)
    entry = json.loads(line)
    assert entry["request_id"] == "req-123"
    assert entry["message"] == "hello [email]"
    assert entry["tag"] == "verify"
    assert "secret" not in entry
    assert entry["level"] == "WARNING"


def test_errors_name_their_type_only() -> None:
    entry = record("failed")
    entry.exc_info = (ValueError, ValueError("password=hunter2"), None)
    assert json.loads(JsonFormatter().format(entry))["error"] == "ValueError"


def test_configure_logging_installs_one_json_handler() -> None:
    root = logging.getLogger()
    saved = root.handlers[:], root.level
    try:
        configure_logging("WARNING")
        assert len(root.handlers) == 1
        assert isinstance(root.handlers[0].formatter, JsonFormatter)
    finally:
        root.handlers, level = saved
        root.setLevel(level)
