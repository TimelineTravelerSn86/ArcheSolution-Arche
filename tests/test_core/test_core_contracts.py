from typing import Protocol

from arche.core import (
    conformance,
    contract_of,
    is_protocol,
    strict_contract_of,
    surface_of,
)
from arche.core.nixhash import compress_hash, nix_base32


def make(body):
    """A Protocol class built from ``body`` (a dict of members), named Store."""
    return type(Protocol)("Store", (Protocol,), body)


def test_the_original_fingerprints_in_the_report_are_unchanged():
    from arche.logging import LoggerProtocol
    from arche.pool import PoolProtocol

    assert contract_of(LoggerProtocol) == "0defa9948883ba16"
    assert contract_of(PoolProtocol) == "da7f5ba23a3ad114"


def test_the_strict_fingerprint_sees_what_the_name_only_fingerprint_cannot():
    def get(self, key): ...
    async def aget(self, key): ...
    def get2(self, key, default=None): ...

    base, widened, asynced = make({"get": get}), make({"get": get2}), make({"get": aget})
    prop = make({"get": property(lambda self: 1)})
    assert contract_of(base) == contract_of(widened) == contract_of(asynced) == contract_of(prop)
    strict = {strict_contract_of(c) for c in (base, widened, asynced, prop)}
    assert len(strict) == 4  # each change of shape is a different contract


def test_the_strict_fingerprint_ignores_member_order_and_includes_the_module():
    def a(self): ...
    def b(self, x): ...

    one, two = make({"a": a, "b": b}), make({"b": b, "a": a})
    assert strict_contract_of(one) == strict_contract_of(two)
    other = make({"a": a, "b": b})
    other.__module__ = "elsewhere"
    assert strict_contract_of(other) != strict_contract_of(one)


def test_a_plain_class_is_not_a_protocol_and_has_no_contract_to_break():
    class Plain: ...

    assert not is_protocol(Plain) and is_protocol(make({}))
    assert surface_of(Plain).members == () and conformance(Plain, object()) == ()


def test_conformance_names_what_is_missing_and_what_does_not_fit():
    def get(self, key): ...
    def put(self, key, value=None): ...

    Store = make({"get": get, "put": put, "size": property(lambda self: 0)})

    class Good:
        size = 3

        def get(self, key): ...
        def put(self, key, value=None, extra=1): ...  # extra optional parameter is fine

    class Bad:
        get = 5

        def put(self, key, value, required_extra): ...

    assert conformance(Store, Good()) == ()
    problems = {v.member: v.problem for v in conformance(Store, Bad())}
    assert "not callable" in problems["get"]
    assert "cannot be called" in problems["put"]
    assert "missing" in problems["size"]


def test_conformance_does_not_run_properties_and_accepts_dynamic_services():
    Store = make({"size": property(lambda self: 0)})

    class Loud:
        @property
        def size(self):
            raise AssertionError("checking must have no side effects")

    class Dynamic:
        def __getattr__(self, name):
            if name == "size":
                return 1
            raise AttributeError(name)

    assert conformance(Store, Loud()) == () and conformance(Store, Dynamic()) == ()


def test_variadic_signatures_are_honoured_in_both_directions():
    def call(self, *args, **kwargs): ...

    Store = make({"call": call})

    class Forwarding:
        def call(self, *args, **kwargs): ...

    class Narrow:
        def call(self, one): ...

    assert conformance(Store, Forwarding()) == ()
    assert conformance(Store, Narrow())


def test_the_real_logger_and_pool_honour_their_protocols():
    from arche.logging import LogApi, LoggerProtocol
    from arche.pool import PoolApi, PoolProtocol

    assert conformance(LoggerProtocol, LogApi().provided()[LoggerProtocol]) == ()
    pool = PoolApi()
    try:
        assert conformance(PoolProtocol, pool.provided()[PoolProtocol]) == ()
    finally:
        pool.close() if hasattr(pool, "close") else None


def test_the_nix_hash_helpers_moved_to_the_kernel_are_still_importable_from_logging():
    from arche.logging import naming

    assert naming.nix_base32 is nix_base32 and naming.compress_hash is compress_hash
    assert nix_base32(bytes(20)) == "0" * 32 and len(compress_hash(bytes(range(32)))) == 20
