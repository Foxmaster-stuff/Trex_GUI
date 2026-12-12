"""Stand-ins for the TRex Python client, used by the tests only when TRex is not installed.

They let the web code import and plan tests without TRex. Nothing here sends packets.
"""


class Stub:
    def __init__(self, *args, **kw):
        self.args, self.kw = args, kw

    def __truediv__(self, other):          # scapy-style layering: Ether() / IP()
        return self

    def __len__(self):
        return 42

    def __bytes__(self):
        return b"\0" * 42


def make(*names):
    return {n: type(n, (Stub,), {}) for n in names}
