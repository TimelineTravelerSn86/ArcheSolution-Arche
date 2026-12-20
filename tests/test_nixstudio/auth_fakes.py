"""Stand-ins and scaffolding shared by the auth tests."""

import asyncio
from types import SimpleNamespace

from arche.engine.presets import standard
from arche.ext.database import DatabaseApi
from arche.settings import EnvSource, SettingsApi
from nixstudio.auth import AuthApi, AuthProtocol, ProviderIdentity
from nixstudio.notebooks import NotebooksApi, NotebooksProtocol
from nixstudio.runner import RunnerApi
from nixstudio.terminal import TerminalApi, TerminalProtocol

START = 1_700_000_000.0


class Clock:
    """A clock the test moves by hand."""

    def __init__(self, now=START):
        self.now = now

    def __call__(self):
        return self.now

    def advance(self, seconds):
        self.now += seconds


class FakeProvider:
    """An identity provider that answers what the test tells it to."""

    def __init__(self, identity=None, error=None, name="fake", label="Fake"):
        self.name, self.label = name, label
        self.identity_value = identity or ProviderIdentity(
            "subject-1", "Ada Lovelace", "ada@example.org"
        )
        self.error = error
        self.calls = []
        self.authorized = []

    def authorize_url(self, *, redirect_uri, state, challenge):
        self.authorized.append(
            {"redirect_uri": redirect_uri, "state": state, "challenge": challenge}
        )
        return f"https://idp.example/authorize?state={state}"

    async def identity(self, http, *, code, verifier, redirect_uri):
        self.calls.append(
            {"code": code, "verifier": verifier, "redirect_uri": redirect_uri, "http": http}
        )
        if self.error is not None:
            raise self.error
        return self.identity_value

    @property
    def state(self):
        return self.authorized[-1]["state"]


def providers_of(*fakes):
    return {fake.name: (lambda config, fake=fake: fake) for fake in fakes}


class FakeHttp:
    """Scripted HTTP: ``replies`` maps ``(method, url)`` to a reply, or a list used in turn."""

    def __init__(self, replies):
        self.replies, self.calls = replies, []

    def _answer(self, method, url, **record):
        self.calls.append({"method": method, "url": url, **record})
        reply = self.replies[(method, url)]
        if isinstance(reply, list):
            reply = reply.pop(0)
        if isinstance(reply, Exception):
            raise reply
        return reply

    async def post_form(self, url, data, headers=None):
        return self._answer("POST", url, data=dict(data), headers=dict(headers or {}))

    async def get(self, url, headers=None):
        return self._answer("GET", url, headers=dict(headers or {}))


def build_engine(
    env=None,
    *,
    providers=None,
    http=None,
    clock=None,
    erasers=(),
    notebooks=True,
    terminal=True,
    auth=None,
):
    environ = {
        "ARCHE_LOG_CONSOLE": "false",
        "ARCHE_DB_PATH": ":memory:",
        "ARCHE_RUNNER_MODE": "simulated",
        **(env or {}),
    }
    settings_api = SettingsApi(sources=[EnvSource(environ=environ)])
    engine = standard(settings=settings_api).use(DatabaseApi()).use(RunnerApi())
    if notebooks:
        engine.use(NotebooksApi())
    if terminal:
        engine.use(TerminalApi())
    api = auth or AuthApi(providers=providers, http=http, erasers=erasers, clock=clock or Clock())
    engine.use(api)
    return engine, settings_api, api


def scenario(env=None, **options):
    """Run an async test body ``body(svc, ctx)`` against a started engine."""

    def decorate(body):
        def test():
            local = dict(options)
            provider = local.pop("provider", FakeProvider())
            clock = local.pop("clock", Clock())
            local.setdefault("providers", providers_of(provider))
            engine, settings_api, api = build_engine(env, clock=clock, **local)

            async def main():
                async with engine:
                    ctx = SimpleNamespace(
                        engine=engine,
                        settings=settings_api.settings,
                        clock=clock,
                        provider=provider,
                        api=api,
                        notebooks=engine.get_optional(NotebooksProtocol),
                        terminal=engine.get_optional(TerminalProtocol),
                    )
                    return await body(engine.get(AuthProtocol), ctx)

            return asyncio.run(main())

        test.__name__, test.__doc__ = body.__name__, body.__doc__
        return test

    return decorate
