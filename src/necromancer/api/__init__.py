"""The HTTP API and the server that also serves the site."""


def create_app(*args, **kwargs):
    from necromancer.api.app import create_app as _create_app

    return _create_app(*args, **kwargs)
