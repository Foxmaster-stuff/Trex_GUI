def wrpcap(path, pkts):
    with open(path, "wb") as f:
        f.write(b"\xd4\xc3\xb2\xa1")
