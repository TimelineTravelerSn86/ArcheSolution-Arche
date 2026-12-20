{
  description = "Arche and Nix Studio: a Python back-end, dev environment powered by devenv";

  nixConfig = {
    extra-substituters = ["https://devenv.cachix.org"];
    extra-trusted-public-keys = [
      "devenv.cachix.org-1:w1cLUi8dv3hnoSPGAuibQv+f9TZLr6cv/Hm9XgU50cw="
    ];
  };

  inputs = {
    nixpkgs.url = "github:cachix/devenv-nixpkgs/rolling";
    flake-parts.url = "github:hercules-ci/flake-parts";
    devenv.url = "github:cachix/devenv";
    nix2container = {
      url = "github:nlewo/nix2container";
      inputs.nixpkgs.follows = "nixpkgs";
    };
    mk-shell-bin.url = "github:rrbutani/nix-mk-shell-bin";
    devenv.inputs.nixpkgs.follows = "nixpkgs";
  };

  outputs = inputs @ {flake-parts, ...}:
    flake-parts.lib.mkFlake {inherit inputs;} {
      imports = [inputs.devenv.flakeModule];

      systems = [
        "x86_64-linux"
        "aarch64-linux"
        "x86_64-darwin"
        "aarch64-darwin"
      ];

      perSystem = {pkgs, ...}: {
        # Same modules as devenv.nix: one source of truth for
        # `nix develop --impure` and the devenv CLI.
        devenv.shells.default = {
          imports = [./nix/devenv];
        };

        # `nix fmt`
        formatter = pkgs.alejandra;

        # `nix flake check --impure`
        checks = {
          ruff = pkgs.runCommand "ruff-check" {nativeBuildInputs = [pkgs.ruff];} ''
            cd ${inputs.self}
            ruff check --no-cache .
            ruff format --check --no-cache .
            touch $out
          '';
          alejandra = pkgs.runCommand "alejandra-check" {nativeBuildInputs = [pkgs.alejandra];} ''
            cd ${inputs.self}
            alejandra --check --quiet .
            touch $out
          '';
        };

        # packages.default = ...;  # add uv2nix here when you need `nix build`
      };
    };
}
