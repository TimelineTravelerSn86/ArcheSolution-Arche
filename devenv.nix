# Entry point for the devenv CLI. All real config lives in ./nix/devenv,
# which flake.nix imports too, so both entry points stay identical.
{
  imports = [./nix/devenv];
}
