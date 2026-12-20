{...}: {
  # Available on PATH inside the shell; `devenv info` lists them.
  scripts = {
    fmt = {
      description = "Format Python and Nix (writes files)";
      exec = ''
        ruff check --fix .
        ruff format .
        alejandra --quiet .
      '';
    };
    lint = {
      description = "Lint without modifying files";
      exec = ''
        ruff check .
        ruff format --check .
        alejandra --check --quiet .
      '';
    };
    typecheck = {
      description = "Run mypy";
      exec = "uv run mypy src";
    };
    test-unit = {
      description = "Fast tests, no services needed";
      exec = ''uv run pytest -m "not integration and not e2e and not real_nix" "$@"'';
    };
    test-all = {
      description = "Full test suite (needs `devenv up` running)";
      exec = ''uv run pytest "$@"'';
    };
    audit = {
      description = "Audit the seven design principles: source files, then the wired system";
      exec = ''
        set -e
        uv run python -m arche lint src/arche src/nixstudio --strict
        uv run python -m arche check nixstudio.app:build_engine
        # enforced once arche.lock is committed: the architecture changes only on purpose
        if [ -f arche.lock ]; then
          uv run python -m arche lock nixstudio.app:build_engine --check
        fi
      '';
    };
    check = {
      description = "What CI runs: lint, typecheck, principle audit, unit tests";
      exec = ''
        set -e
        lint
        typecheck
        audit
        test-unit
      '';
    };
    db-shell = {
      description = "sqlite3 shell on the dev database (state/arche.sqlite3)";
      exec = ''sqlite3 "$DEVENV_ROOT/state/arche.sqlite3" "$@"'';
    };
  };

  # Used by `devenv test`: the tests that need something outside the process (a real Redis, a
  # real server). Unit tests are `check`'s business. CI adds `--profile redis`.
  enterTest = ''
    uv run pytest -m "integration or e2e"
  '';
}
