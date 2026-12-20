"""The form of a system: a content-addressed description of what Arche composed, a lock file
for it, and a diff that says whether a change breaks anything (``docs/arche/principles.md``)."""

from __future__ import annotations

from arche.form.compat import Call, redirected, rejected_call
from arche.form.diff import Change, Delta, Level, Verdict, compare_member, diff
from arche.form.lockfile import (
    DEFAULT_LOCK,
    LockError,
    StaleFormatError,
    dumps,
    loads,
    read,
    write,
)
from arche.form.model import (
    Connection,
    ExtensionForm,
    Form,
    MemberForm,
    ParameterForm,
    ParameterKind,
    SettingForm,
)
from arche.form.snapshot import contract_form, contract_name, snapshot

__all__ = [
    "DEFAULT_LOCK",
    "Call",
    "Change",
    "Connection",
    "Delta",
    "ExtensionForm",
    "Form",
    "Level",
    "LockError",
    "MemberForm",
    "ParameterForm",
    "ParameterKind",
    "SettingForm",
    "StaleFormatError",
    "Verdict",
    "compare_member",
    "contract_form",
    "contract_name",
    "diff",
    "dumps",
    "loads",
    "read",
    "redirected",
    "rejected_call",
    "snapshot",
    "write",
]
