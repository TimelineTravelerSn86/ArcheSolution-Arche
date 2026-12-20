# Started with `devenv up`. Nix Studio is one process: it creates and migrates its own SQLite
# database at start-up (db_auto_migrate), so there is nothing to run before it.
{...}: {
  processes = {
    api = {
      exec = "uv run uvicorn nixstudio.app:create_app --factory --reload --host 127.0.0.1 --port 8000";
      process-compose.readiness_probe = {
        http_get = {
          host = "127.0.0.1";
          port = 8000;
          path = "/health";
        };
        initial_delay_seconds = 3;
        period_seconds = 5;
      };
    };
  };
}
