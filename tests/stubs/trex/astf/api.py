from trex import make, Stub
globals().update(make("ASTFClient", "ASTFProfile", "ASTFIPGen", "ASTFIPGenDist", "ASTFIPGenGlobal", "ASTFCapInfo",
                      "ASTFProgram", "ASTFTCPClientTemplate", "ASTFTCPServerTemplate", "ASTFTemplate"))


class ASTFGlobalInfo(Stub):                  # profile-wide TCP settings: gi.tcp.mss = ...
    def __init__(self, *a, **kw):
        super().__init__(*a, **kw)
        self.tcp = Stub()
