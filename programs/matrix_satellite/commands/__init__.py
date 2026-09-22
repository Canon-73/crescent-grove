"""コマンドモジュール集約"""
from commands import help_cmd, read_cmd, send_cmd, status_cmd, poll_cmd

REGISTRY = {}
# scheduler 専用で、柚月の help や「もしかして」候補には出さないコマンド
HIDDEN = set()


def _register(module):
    for name, func in getattr(module, "COMMANDS", {}).items():
        REGISTRY[name] = func
    HIDDEN.update(getattr(module, "HIDDEN", set()))


_register(help_cmd)
_register(read_cmd)
_register(send_cmd)
_register(status_cmd)
_register(poll_cmd)
