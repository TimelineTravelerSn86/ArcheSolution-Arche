"""The workspace module's reserved settings."""

from __future__ import annotations

from arche.core import SettingRef, SettingsView
from arche.core.casts import positive_int


class WorkspaceConfig(SettingsView):
    allow = SettingRef("workspace_allow", "member", str, "Account kinds that may use a workspace.")
    runtime = SettingRef("workspace_runtime", "runsc", str, "OCI runtime (gVisor).")
    network = SettingRef("workspace_network", "nixws", str, "Docker network.")
    image = SettingRef("workspace_image", "nixos/nix:latest", str, "Container image.")
    memory = SettingRef("workspace_memory", "2g", str, "Memory limit.")
    cpus = SettingRef("workspace_cpus", "1", str, "CPU limit.")
    max_active = SettingRef("workspace_max_active", 10, positive_int, "Workspaces running at once.")
    idle = SettingRef(
        "workspace_idle", 43200, positive_int, "Idle seconds before a terminal closes."
    )
    max_sandboxes = SettingRef("workspace_max_sandboxes", 3, positive_int, "Sandboxes per user.")
    max_sessions = SettingRef("workspace_max_sessions", 8, positive_int, "Open shells per user.")
    dns = SettingRef("workspace_dns", "1.1.1.1", str, "Public DNS server of a sandbox.")
    disk_gb = SettingRef("workspace_disk_gb", 10, positive_int, "Disk per sandbox, GiB.")
    nixpkgs = SettingRef("workspace_nixpkgs", "", str, "Default nixpkgs commit for cells.")
