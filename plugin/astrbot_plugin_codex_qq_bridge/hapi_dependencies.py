"""Use the installed connector in plugin mode, the licensed bundle otherwise.

Do not create fake AstrBot modules or import a plugin entrypoint in standalone mode.
"""
import importlib
import sys


def _connector():
    installed = ('astrbot_plugin_hapi_connector', 'data.plugins.astrbot_plugin_hapi_connector') if 'astrbot' in sys.modules else ()
    for name in installed:
        try:
            client = importlib.import_module(name + '.hapi_client')
        except ModuleNotFoundError as error:
            if error.name and (name == error.name or name.startswith(error.name + '.')):
                continue
            raise
        return importlib.import_module(name), client
    from reference import astrbot_plugin_hapi_connector as package
    from reference.astrbot_plugin_hapi_connector import hapi_client
    return package, hapi_client


_package, _client = _connector()
AsyncHapiClient = _client.AsyncHapiClient
file_ops = getattr(_package, 'file_ops', None) or importlib.import_module(_package.__name__ + '.file_ops')
formatters = getattr(_package, 'formatters', None) or importlib.import_module(_package.__name__ + '.formatters')
session_ops = getattr(_package, 'session_ops', None) or importlib.import_module(_package.__name__ + '.session_ops')
