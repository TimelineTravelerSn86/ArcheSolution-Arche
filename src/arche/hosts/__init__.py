"""Host adapters: thin glue between the engine and a web framework.

``arche.hosts.asgi`` and ``arche.hosts.health`` use no framework at all. ``arche.hosts.fastapi``
needs FastAPI and is therefore never imported by this package.
"""
