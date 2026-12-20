# Opt-in extras. Usage (devenv CLI):
#   devenv --profile redis up
{...}: {
  profiles = {
    # Nix Studio does not use Redis; the arche.ext.redis extension does, and its integration
    # tests (tests/integration/test_redis_real.py) need a server. CI starts it with this.
    redis.module = {lib, ...}: {
      services.redis = {
        enable = true;
        port = 6379;
      };
      # without this the test would skip itself ("server unreachable") while Redis is starting
      enterTest = lib.mkBefore "wait_for_port 6379";
    };

    # For the browser app, once it lives in ./web.
    frontend.module = {
      languages.javascript = {
        enable = true;
        pnpm.enable = true;
        pnpm.install.enable = true;
      };
      processes.web = {
        exec = "pnpm --dir web dev";
        process-compose.depends_on.api.condition = "process_started";
      };
    };
  };
}
