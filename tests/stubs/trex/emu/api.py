from trex import Stub, make
globals().update(make("EMUClient", "EMUNamespaceObj", "EMUClientObj"))


class EMUNamespaceKey(Stub):
    def __eq__(self, other):
        return isinstance(other, EMUNamespaceKey) and self.kw == other.kw

    def __hash__(self):
        return hash(repr(sorted(self.kw.items())))


class EMUClientKey(Stub):
    def __init__(self, ns_key, mac):
        super().__init__(ns_key, mac)
        self.ns_key, self.mac = ns_key, mac


class _Addr(Stub):
    def V(self):
        return self.args[0]


Mac = Ipv4 = Ipv6 = _Addr
