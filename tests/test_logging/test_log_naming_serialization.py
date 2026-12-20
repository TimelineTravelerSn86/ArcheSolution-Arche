import hashlib
import re

import pytest

from arche.logging import (
    Caller,
    HashedNameStrategy,
    JsonCodec,
    JsonFormatter,
    Level,
    LogRecord,
    PlainNameStrategy,
    nix_base32,
)
from arche.logging.naming import compress_hash


def test_nix_base32_matches_the_well_known_empty_sha256_vector():
    digest = hashlib.sha256(b"").digest()
    assert nix_base32(digest) == "0mdqa9w1p6cmli6976v4wi0sw9r4p5prkj7lzfd1877wk11c9c73"


def test_compress_hash_folds_to_requested_size():
    assert len(compress_hash(hashlib.sha256(b"x").digest(), 20)) == 20


def test_hashed_name_shape_and_reproducibility():
    a = HashedNameStrategy(salt=b"s").filename("app.log")
    assert re.fullmatch(r"[0-9a-df-np-sv-z]{32}app\.log", a)
    assert a == HashedNameStrategy(salt=b"s").filename("app.log")
    assert a != HashedNameStrategy(salt=b"t").filename("app.log")
    assert HashedNameStrategy().filename("app.log") != HashedNameStrategy().filename("app.log")


def test_patterns_cover_the_family():
    assert PlainNameStrategy().pattern("app.log") == "app.log*"
    assert HashedNameStrategy().pattern("app.log") == "?" * 32 + "app.log*"


def test_json_codec_round_trip_and_stringifies_unknown_types(tmp_path):
    record = LogRecord(
        timestamp=12.5,
        level=Level.WARNING,
        logger="arche.db",
        message="hi ü",
        fields={"path": tmp_path, "n": 1},
        exception="Traceback...",
        caller=Caller("m", "f", 3),
        process=7,
        thread="T",
    )
    decoded = JsonCodec().decode(JsonCodec().encode(record))
    assert decoded.level is Level.WARNING and decoded.message == "hi ü"
    assert dict(decoded.fields) == {"path": str(tmp_path), "n": 1}
    assert decoded.caller == Caller("m", "f", 3) and (decoded.process, decoded.thread) == (7, "T")


def test_json_formatter_is_one_line():
    record = LogRecord(timestamp=0.0, level=Level.INFO, logger="a", message="x")
    line = JsonFormatter().format(record)
    assert "\n" not in line and line.startswith("{")


def test_level_parsing():
    assert Level.parse("warn") is Level.WARNING
    assert Level.parse(25) is Level.INFO
    assert Level.parse(0) is Level.TRACE
    with pytest.raises(ValueError):
        Level.parse("loud")
