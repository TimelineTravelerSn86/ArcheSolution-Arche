{
  pkgs,
  config,
  lib,
  ...
}: {
  name = "arche";

  # The dotenv integration is CLI-only; direnv loads .env for the flake fallback.
  dotenv.enable = !config.devenv.flakesIntegration;

  # Non-secret defaults. Nix Studio keeps its data in SQLite under ./state, so there is no
  # database URL to set; every other setting lives in arche.toml (or in ARCHE_* variables).
  env = {
    ARCHE_SETTINGS_CONFIG_FILE = "${config.devenv.root}/arche.toml";
  };

  # System-level tooling and native libs. Python deps live in pyproject.toml.
  # ruff and alejandra come from Nix so hooks, scripts and CI share one version.
  packages = with pkgs;
    [
      git
      just
      jq
      curl
      ruff
      alejandra
      typos
      sqlite
      openssl
      pkg-config
    ]
    # confines bash cells (runner_sandbox); Linux only
    ++ lib.optionals stdenv.isLinux [
      bubblewrap
    ];

  enterShell = ''
    echo "arche dev shell · $(python --version) · uv $(uv --version | cut -d' ' -f2)"
  '';
}
