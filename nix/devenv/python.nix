{pkgs, ...}: {
  languages.python = {
    enable = true;
    package = pkgs.python314;
    uv = {
      enable = true;
      sync = {
        enable = true; # runs `uv sync` on shell entry
        allExtras = true;
        allGroups = true;
      };
    };
  };

  env = {
    UV_PYTHON_DOWNLOADS = "never"; # always use the Nix-provided interpreter
    PYTHONDONTWRITEBYTECODE = "1";
    PYTHONUNBUFFERED = "1";
  };
}
