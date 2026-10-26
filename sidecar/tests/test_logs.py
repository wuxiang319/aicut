"""Log files: time-stamped, size-limited, and without the API keys that end up in request URLs."""

import logging

from aicut_agent import logs


def test_redact_blanks_secrets_in_urls_and_headers():
    url = "GET https://pixabay.com/api/?key=12345-abcdef&q=sunset&page=1 \"HTTP/1.1 200 OK\""
    out = logs.redact(url)
    assert "12345-abcdef" not in out and "key=***" in out and "q=sunset" in out and "page=1" in out
    assert "tok123456789" not in logs.redact("https://freesound.org/apiv2/search?query=a&token=tok123456789")
    assert "client_id=***" in logs.redact("https://api.jamendo.com/v3.0/tracks/?client_id=abcd1234&format=json")
    assert "Bearer ***" in logs.redact("Authorization: Bearer abcdefghijklmnop")
    assert logs.redact("nothing secret: monkey=1 tokenize") == "nothing secret: monkey=1 tokenize"


def test_brief_shortens_long_values():
    text = logs.brief({"text": "字" * 500, "n": 3, "path": "C:/a.mp4"}, 20)
    assert "text=" + "字" * 20 + "…" in text and "n=3" in text and "path=C:/a.mp4" in text
    assert logs.brief(None) == "{}"


def test_setup_writes_a_timestamped_redacted_file(tmp_path, monkeypatch):
    monkeypatch.setenv("AICUT_LOG_DIR", str(tmp_path / "logs"))
    root = logging.getLogger()
    saved = (list(root.handlers), root.level, getattr(root, "_aicut_configured", False))
    root._aicut_configured = False
    try:
        path = logs.setup("unit-test", stderr=False)
        assert path == tmp_path / "logs" / "unit-test.log"
        log = logging.getLogger("aicut.test")
        log.info("GET https://x.test/?key=SECRETKEY123 ok")
        try:
            raise RuntimeError("boom https://x.test/?token=TOPSECRET99")
        except RuntimeError:
            log.exception("failed")
        for h in root.handlers:
            h.flush()
        text = path.read_text(encoding="utf-8")
        assert "SECRETKEY123" not in text and "TOPSECRET99" not in text
        assert "INFO aicut.test: GET https://x.test/?key=*** ok" in text
        assert "ERROR aicut.test: failed" in text and "RuntimeError" in text
        assert text.split()[0].count("-") == 2  # starts with a date
    finally:
        for h in list(root.handlers):
            h.close()
            root.removeHandler(h)
        for h in saved[0]:
            root.addHandler(h)
        root.setLevel(saved[1])
        root._aicut_configured = saved[2]


def test_unwritable_log_dir_does_not_stop_the_service(tmp_path, monkeypatch):
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("AICUT_LOG_DIR", str(blocker / "sub"))  # a directory below a file cannot be created
    root = logging.getLogger()
    saved = (list(root.handlers), root.level, getattr(root, "_aicut_configured", False))
    root._aicut_configured = False
    try:
        assert logs.setup("unit-test2", stderr=False) is None
    finally:
        for h in list(root.handlers):
            root.removeHandler(h)
        for h in saved[0]:
            root.addHandler(h)
        root.setLevel(saved[1])
        root._aicut_configured = saved[2]
