"""The simulated ``/etc/nixos/configuration.nix``: a default one, and a reader for it.

The reader is not a Nix evaluator. It looks for three patterns (the packages listed in
``environment.systemPackages``, ``services.<name>.enable = true;`` and
``networking.hostName = "...";``) so that editing the file and running ``nixos-rebuild`` has a
visible effect. It reads the whole text, so a line appended after the final ``}`` counts.
"""

from __future__ import annotations

import re
from dataclasses import dataclass

DEFAULT_CONFIG = """\
# Edit this configuration file to define what should be installed on
# your system. Help is available in the configuration.nix(5) man page
# and in the NixOS manual (accessible by running `nixos-help`).

{ config, pkgs, ... }:

{
  imports = [ ./hardware-configuration.nix ];

  boot.loader.systemd-boot.enable = true;
  networking.hostName = "{hostname}";

  environment.systemPackages = with pkgs; [
    vim
  ];

  system.stateVersion = "24.05";
}
"""

#: ``services.<option>.enable`` this simulation knows, and the systemd unit each one starts.
SERVICES: dict[str, str] = {
    "nginx": "nginx",
    "openssh": "sshd",
    "postgresql": "postgresql",
    "tailscale": "tailscaled",
}

_COMMENT = re.compile(r"#[^\n]*")
_SYSTEM_PACKAGES = re.compile(
    r"environment\.systemPackages\s*=\s*(?:with\s+pkgs\s*;\s*)?\[(.*?)\]", re.DOTALL
)
_IDENTIFIER = re.compile(r"[A-Za-z_][\w'-]*(?:\.[A-Za-z_][\w'-]*)*")
_SERVICE = re.compile(r"services\.([\w-]+)\.enable\s*=\s*(true|false)\s*;")
_HOSTNAME = re.compile(r'networking\.hostName\s*=\s*"([^"]*)"\s*;')


@dataclass(frozen=True, slots=True)
class ConfigFacts:
    packages: tuple[str, ...]
    services: tuple[str, ...]  # option names, e.g. "openssh"
    hostname: str | None


def default_config(hostname: str) -> str:
    return DEFAULT_CONFIG.replace("{hostname}", hostname)


def read_config(text: str) -> ConfigFacts:
    code = _COMMENT.sub("", text)
    packages: list[str] = []
    for block in _SYSTEM_PACKAGES.findall(code):
        for item in _IDENTIFIER.findall(block):
            name = item.removeprefix("pkgs.")
            if name not in packages:
                packages.append(name)
    services = [name for name, value in _SERVICE.findall(code) if value == "true"]
    hostname = _HOSTNAME.findall(code)
    return ConfigFacts(
        tuple(packages), tuple(dict.fromkeys(services)), hostname[-1] if hostname else None
    )
