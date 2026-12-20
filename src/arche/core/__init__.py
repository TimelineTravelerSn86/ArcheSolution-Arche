"""Primitives shared by every arche module."""

from arche.core.contracts import (
    Kind,
    Member,
    Surface,
    Violation,
    conformance,
    is_protocol,
    member_types,
    signature_of,
    strict_contract_of,
    surface_of,
)
from arche.core.deferred import DeferredLogger, ExcInfo, LogTarget
from arche.core.descriptors import SettingRef, SettingsView
from arche.core.health import Health, Status, worst
from arche.core.laws import Law, check_laws, check_laws_async, law, laws_of
from arche.core.nixhash import compress_hash, nix_base32
from arche.core.ports import Connector, Handle, ModuleSpec, contract_of, protocol_members
from arche.core.redact import redact_url
from arche.core.switch import SettingsSwitch

__all__ = [
    "Connector",
    "DeferredLogger",
    "ExcInfo",
    "Handle",
    "Health",
    "Kind",
    "Law",
    "LogTarget",
    "Member",
    "ModuleSpec",
    "SettingRef",
    "SettingsSwitch",
    "SettingsView",
    "Status",
    "Surface",
    "Violation",
    "check_laws",
    "check_laws_async",
    "compress_hash",
    "conformance",
    "contract_of",
    "is_protocol",
    "law",
    "laws_of",
    "member_types",
    "nix_base32",
    "protocol_members",
    "redact_url",
    "signature_of",
    "strict_contract_of",
    "surface_of",
    "worst",
]
