"""
Watches a long-running test minute by minute.

Every second the engine passes in cumulative counters. They are folded into one-minute buckets; each
finished minute is checked against the limits (packet loss, delay, connection success) and turned into
events ("loss started", "back to normal", "link down", ...). Minutes rather than seconds, because
packets that are still on the wire make per-second loss numbers jump around.
"""
import time

KEEP_EVENTS = 500


def _f(n):
    return format(int(round(n)), ",")


class SoakWatcher:
    def __init__(self, mode, limits, on_event=None, minute=60):
        self.mode = mode                      # "packets" | "connections"
        self.lim = limits                     # {"loss_pct": 0, "lat_us": None, "conn_ok_pct": 99.9}
        self.on_event = on_event or (lambda ev: None)
        self.minute = minute
        self.minutes = []
        self.events = []
        self.bucket = None
        self.prev = None
        self.state = {"loss": None, "delay": None, "conn": None}     # start time of an ongoing problem
        self.acc = {"loss": 0, "delay": 0, "conn": 0}                 # lost packets / failed conns during it
        self.links = {}
        self.t0 = None

    # ------------------------------------------------------------------ input
    def on_second(self, r):
        """r: {"t": epoch, cumulative counters..., rates}. Packets: sent, recv, ldrop, tx_bps, rx_bps, lat,
        lat_max. Connections: att, conn, drops, cps, flows, tx_bps, rx_bps."""
        if self.t0 is None:
            self.t0 = r["t"]
        if self.prev is None:                 # first second only sets the baseline
            self.prev = r
            self.bucket = self._new_bucket(r)
            return
        b = self.bucket
        b["n"] += 1
        b["tx_bps"] += r.get("tx_bps", 0)
        b["rx_bps"] += r.get("rx_bps", 0)
        b["tx_pps"] += r.get("tx_pps", 0)
        b["rx_pps"] += r.get("rx_pps", 0)
        if r.get("lat") is not None:
            b["lat"] = max(b["lat"] or 0, r["lat"])
        if r.get("lat_max") is not None:
            b["lat_max"] = max(b["lat_max"] or 0, r["lat_max"])
        if self.mode == "connections":
            b["cps"] += r.get("cps", 0)
            b["flows"] = max(b["flows"], r.get("flows", 0))
        b["last"] = r
        self.prev = r
        if r["t"] - b["start"] >= self.minute:
            self._close(b)
            self.bucket = self._new_bucket(r)

    def on_link(self, port, up, t=None):
        t = t or time.time()
        was = self.links.get(port)
        self.links[port] = up
        if was is None or was == up:
            return
        self._event(t, "link_up" if up else "link_down",
                    "Port %d link is back up" % port if up else "Port %d lost its link" % port)

    def finish(self, t=None):
        """Close the last (partial) minute and end ongoing problems."""
        b = self.bucket
        if b and b["n"] >= 5:
            self._close(b, partial=True)
        self.bucket = None

    # ------------------------------------------------------------------ minutes
    def _new_bucket(self, r):
        return {"start": r["t"], "first": r, "last": r, "n": 0, "tx_bps": 0.0, "rx_bps": 0.0, "tx_pps": 0.0, "rx_pps": 0.0, "lat": None,
                "lat_max": None, "cps": 0.0, "flows": 0}

    def _close(self, b, partial=False):
        f, l, n = b["first"], b["last"], max(1, b["n"])
        m = {"t": round(b["start"] - self.t0), "end": round(l["t"] - self.t0), "tx": b["tx_bps"] / n,
             "rx": b["rx_bps"] / n,
             "txp": b["tx_pps"] / n, "rxp": b["rx_pps"] / n, "bad": []}
        if self.mode == "packets":
            sent = l["sent"] - f["sent"]
            recv = l["recv"] - f["recv"]
            lost = max(0, sent - recv)
            ldrop = max(0, l.get("ldrop", 0) - f.get("ldrop", 0))
            pct = 100.0 * lost / sent if sent else 0.0
            m.update(sent=sent, lost=lost, loss_pct=pct, ldrop=ldrop, lat=b["lat"], lat_max=b["lat_max"])
            thr = self.lim.get("loss_pct") or 0
            # Counters are read while packets are still on the wire, so a minute can look a few packets
            # short. Allow for 3x the packets in flight (rate x delay); the sequence-numbered delay
            # stream catches real loss exactly.
            pps = sent / float(max(1, l["t"] - f["t"]))
            noise = 3 * pps * (b["lat"] or 50) / 1e6 + 100
            loss = (ldrop > 0 or lost > noise) if thr == 0 else (lost > noise and pct > thr)
            if not loss:
                lost = 0 if ldrop == 0 else lost              # in-flight jitter is not loss
            if sent == 0:
                if partial:
                    return                                      # a short last minute with nothing sent says nothing
                loss = True                                     # nothing sent at all: the test is stuck
            self._track("loss", loss, b["start"], lost,
                        "Packet loss: %s packets (%.4f %%) in one minute" % (_f(lost), pct) if sent else
                        "Nothing was sent for a minute",
                        "Packet loss stopped after %s; %s packets lost")
            lt = self.lim.get("lat_us")
            if lt:
                slow = (b["lat"] or 0) > lt
                self._track("delay", slow, b["start"], 0,
                            "Delay up to %.0f µs (limit %g µs)" % (b["lat"] or 0, lt),
                            "Delay back under %g µs after %%s" % lt)
            if loss:
                m["bad"].append("loss")
            if lt and (b["lat"] or 0) > lt:
                m["bad"].append("delay")
        else:
            att = l["att"] - f["att"]
            conn = l["conn"] - f["conn"]
            drops = max(0, l.get("drops", 0) - f.get("drops", 0))
            ok = 100.0 * conn / att if att else 100.0
            m.update(att=att, conn=conn, drops=drops, ok_pct=ok, cps=b["cps"] / n, flows=b["flows"])
            thr = self.lim.get("conn_ok_pct") or 99.9
            failing = (att > 0 and ok < thr) or (att == 0 and not partial)
            self._track("conn", failing, b["start"], max(0, att - conn),
                        "Connections failing: %.2f %% succeeded (%s of %s)" % (ok, _f(conn), _f(att)) if att else
                        "No new connections for a minute",
                        "Connections back to normal after %s; %s did not complete")
            if failing:
                m["bad"].append("conn")
        if partial:
            m["partial"] = True
        self.minutes.append(m)

    def _track(self, kind, bad, t, amount, start_text, end_fmt):
        if bad:
            self.acc[kind] += amount
            if self.state[kind] is None:
                self.state[kind] = t
                self._event(t, kind, start_text)
        elif self.state[kind] is not None:
            dur = t - self.state[kind]
            mins = max(1, int(round(dur / 60.0)))
            if end_fmt.count("%s") == 2 and self.acc[kind] == 0:
                text = "Back to normal after %d min" % mins
            elif end_fmt.count("%s") == 2:
                text = end_fmt % ("%d min" % mins, _f(self.acc[kind]))
            else:
                text = end_fmt % ("%d min" % mins)
            self.state[kind] = None
            self.acc[kind] = 0
            self._event(t, "ok", text)

    def _event(self, t, kind, text):
        ev = {"t": t, "at": round(t - (self.t0 or t)), "kind": kind, "text": text}
        self.events.append(ev)
        if len(self.events) > KEEP_EVENTS:
            self.events = self.events[-KEEP_EVENTS:]
        try:
            self.on_event(ev)
        except Exception:
            pass

    # ------------------------------------------------------------------ summary
    def summary(self):
        ms = self.minutes
        bad = [m for m in ms if m["bad"]]
        s = {"minutes": len(ms), "problem_minutes": len(bad), "events": len(self.events),
             "link_drops": len([e for e in self.events if e["kind"] == "link_down"]),
             "ongoing": [k for k, v in self.state.items() if v is not None]}
        if self.mode == "packets":
            s.update(sent=sum(m["sent"] for m in ms), lost=sum(m["lost"] for m in ms),
                     loss_minutes=len([m for m in ms if "loss" in m["bad"]]),
                     delay_minutes=len([m for m in ms if "delay" in m["bad"]]),
                     lat_max=max([m["lat_max"] or 0 for m in ms] or [0]),
                     lat_avg_worst=max([m["lat"] or 0 for m in ms] or [0]))
        else:
            s.update(att=sum(m["att"] for m in ms), conn=sum(m["conn"] for m in ms),
                     fail_minutes=len([m for m in ms if "conn" in m["bad"]]),
                     peak_flows=max([m["flows"] for m in ms] or [0]))
        s["avg_tx_bps"] = sum(m["tx"] for m in ms) / len(ms) if ms else 0
        s["avg_rx_bps"] = sum(m["rx"] for m in ms) / len(ms) if ms else 0
        s["min_rx_bps"] = min([m["rx"] for m in ms if not m.get("partial")] or [0])
        s["avg_rx_pps"] = sum(m.get("rxp", 0) for m in ms) / len(ms) if ms else 0
        s["min_rx_pps"] = min([m.get("rxp", 0) for m in ms if not m.get("partial")] or [0])
        return s
