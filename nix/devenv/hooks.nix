{...}: {
  git-hooks.hooks = {
    # Fast checks on every commit
    ruff.enable = true;
    ruff-format.enable = true;
    alejandra.enable = true;
    typos.enable = true;
    check-yaml.enable = true;
    check-toml.enable = true;
    check-merge-conflicts.enable = true;
    check-added-large-files.enable = true;
    end-of-file-fixer.enable = true;
    trim-trailing-whitespace.enable = true;
    detect-private-keys.enable = true;

    # Needs the project venv, so it runs on push instead of commit
    mypy-project = {
      enable = true;
      name = "mypy";
      entry = "uv run mypy src";
      language = "system";
      pass_filenames = false;
      types = ["python"];
      stages = ["pre-push"];
    };
  };
}
