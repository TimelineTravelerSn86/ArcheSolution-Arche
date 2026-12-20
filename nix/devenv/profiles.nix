# Opt-in extras. Usage (devenv CLI):
#   devenv --profile redis up
{...}: {
  profiles = {
    # Nix Studio does not use Redis; the arche.ext.redis extension does, and its integration
    # tests (tests/integration/test_redis_real.py) need a server. CI starts it with this.
    redis.module = {
      lib,
      pkgs,
      ...
    }: {
      packages = [pkgs.redis];
      services.redis = {
        enable = true;
        port = 6379;
      };
      # Wait for the service without relying on helpers that are not in every devenv CLI release.
      enterTest = lib.mkBefore ''
        for _ in $(seq 1 50); do
          if redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
            break
          fi
          sleep 0.1
        done
        if ! redis-cli -h 127.0.0.1 -p 6379 ping >/dev/null 2>&1; then
          echo "Redis did not become ready on 127.0.0.1:6379" >&2
          exit 1
        fi
      '';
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
