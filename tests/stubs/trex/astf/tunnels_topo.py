from trex import Stub


class TunnelsTopo(Stub):                     # GTP-U tunnel contexts for TRex's tunnel mode
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.tunnel_ctxs = []

    def add_tunnel_ctx(self, **kw):
        self.tunnel_ctxs.append(kw)
