from trex import make
globals().update(make("STLClient", "STLStream", "STLPktBuilder", "STLTXCont", "STLTXSingleBurst", "STLFlowLatencyStats",
                      "STLScVmRaw", "STLVmFlowVar", "STLVmWrFlowVar", "Ether", "IP", "UDP"))
