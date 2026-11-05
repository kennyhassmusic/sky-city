"""AgentConfig (building-types Phase 7, schema bt.agentconfig/1) -> SkysterTraffic's traffic.json.

building-types' city generator writes Saved/CityGen/pipeline/<source>/agents/agentconfig.json for a generated city:
one link per road edge and travel direction with its lanes, lane offsets, speed, how it arrives (signal unit and
group, stop, yield, free), its peak density and spawn share, and the vehicle set it draws from. ASkysterTraffic::Load
(Source/SkyCity/SkysterTraffic.cpp) reads traffic.json in the shape Scripts/roads/roadnet.py writes. This writes
that shape from an AgentConfig, so the generated cities drive with the same traffic code:

  nodes  {"<int>": [x, y]}            plan metres, x east, y north (both repos: UE X = y*100, Y = x*100)
  units  {"<int>": [groups, phase]}   one per signalised junction
  links  [{a, b, p, o, v, c, u, g, hw, n}]
         c: 0 free, 1 signal (u unit, g group), 2 stop. A yield arrives as 2 (the C++ has no yield; it stops and
         goes, which is conservative).
Extra keys the current C++ ignores (FJsonObject keeps unknown fields): per link "id", "cls", "k" (peak vehicles per
km per lane), "share" (its share of the spawned cars), "set" (vehicle set id), "pocket" (left-turn pocket, m);
top level "agentconfig" (source, sha256), "vehicle_sets", "profiles", "spawns" (homes, jobs, parking, gateways).
Using them (spawning by share and by hour, picking bodies from the set, pockets) needs a C++ change: needs UE.

  python3 -I Scripts/vehicles/agentconfig_to_traffic.py agentconfig.json traffic_seed7.json [--check]

Deterministic: same AgentConfig bytes -> same traffic.json bytes.
"""
import argparse
import hashlib
import json
import math
import sys

CTRL = {"free": 0, "signal": 1, "stop": 2, "yield": 2}


def convert(cfg, source_sha=None):
    if cfg.get("schema") != "bt.agentconfig/1":
        raise ValueError("not an AgentConfig (schema %r)" % cfg.get("schema"))
    links = cfg["roads"]["links"]
    ids = sorted({l["a"] for l in links} | {l["b"] for l in links})
    num = {nid: i for i, nid in enumerate(ids)}
    # node positions: a link's untrimmed ends are its nodes; recover them from the trim
    pos = {}
    for l in links:
        (ax, ay), (bx, by) = l["p"]
        L = math.hypot(bx - ax, by - ay) or 1.0
        ux, uy = (bx - ax) / L, (by - ay) / L
        ta, tb = l["trim_m"]
        pos.setdefault(l["a"], (ax - ux * ta, ay - uy * ta))
        pos.setdefault(l["b"], (bx + ux * tb, by + uy * tb))
    out_links = []
    for l in links:
        rec = {"a": num[l["a"]], "b": num[l["b"]], "p": l["p"], "o": list(l["lane_offsets_m"]),
               "v": l["speed_ms"], "c": CTRL[l["arrive"]], "u": l.get("unit", -1) if l["arrive"] == "signal" else -1,
               "g": l.get("group", 0) if l["arrive"] == "signal" else 0, "hw": l["class"] == "highway",
               "n": l["edge"], "id": l["id"], "cls": l["class"], "k": l["density_veh_km_lane"],
               "share": l["spawn_share"], "set": l["vehicle_set"]}
        if l.get("left_pocket_m"):
            rec["pocket"] = l["left_pocket_m"]
        out_links.append(rec)
    units = {str(s["unit"]): [s["groups"], s["phase"]] for s in cfg["roads"]["signals"]}
    group_time = cfg["roads"]["signals"][0]["group_time_s"] if cfg["roads"]["signals"] else 22.0
    return {
        "frame": cfg.get("frame"),
        "attribution": "generated city (building-types AgentConfig %s); owned data, no OSM" % (cfg.get("source") or ""),
        "group_time": group_time,
        "nodes": {str(num[n]): [round(pos[n][0], 2), round(pos[n][1], 2)] for n in ids},
        "units": units,
        "links": out_links,
        "agentconfig": {"source": cfg.get("source"), "seed": cfg.get("seed"), "sha256": source_sha,
                        "node_ids": ids},
        "vehicle_sets": cfg["sets"]["vehicle_sets"],
        "profiles": cfg["profiles"],
        "spawns": [{"id": s["id"], "kind": s["kind"], "edge": s["edge"], "s": s.get("s"),
                    "trips": round(s.get("peak_trips_out", 0) + s.get("peak_trips_in", 0) + s.get("peak_veh_h", 0), 2),
                    "profile": s.get("profile")} for s in cfg["spawns"]],
    }


def check(traffic):
    """Problems ASkysterTraffic::Load would trip on (a link it drops, a signal with no unit, a dead end)."""
    probs = []
    nodes = traffic["nodes"]
    for i, l in enumerate(traffic["links"]):
        if str(l["a"]) not in nodes or str(l["b"]) not in nodes:
            probs.append("link %d: node missing" % i)
        if len(l["p"]) < 2 or not l["o"]:
            probs.append("link %d: needs 2+ points and 1+ lane (Load drops it)" % i)
        L = sum(math.hypot(q[0] - p[0], q[1] - p[1]) for p, q in zip(l["p"], l["p"][1:]))
        if L < 1.0:
            probs.append("link %d: shorter than 1 m (Load drops it)" % i)
        if l["c"] == 1 and str(l["u"]) not in traffic["units"]:
            probs.append("link %d: signal with no unit" % i)
        if l["c"] == 1 and not (0 <= l["g"] < traffic["units"][str(l["u"])][0]):
            probs.append("link %d: group out of range" % i)
    starts = {l["a"] for l in traffic["links"]}
    for i, l in enumerate(traffic["links"]):
        if l["b"] not in starts:
            probs.append("link %d: nothing leaves its far end" % i)
    return probs


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("agentconfig")
    ap.add_argument("out")
    ap.add_argument("--check", action="store_true", help="fail on anything SkysterTraffic::Load would drop")
    a = ap.parse_args(argv)
    raw = open(a.agentconfig, "rb").read()
    traffic = convert(json.loads(raw.decode("utf-8")), hashlib.sha256(raw).hexdigest())
    with open(a.out, "w") as fh:
        json.dump(traffic, fh, separators=(",", ":"), sort_keys=True)
    probs = check(traffic)
    print("traffic: %d links, %d lanes, %d signal units, %d problems" % (
        len(traffic["links"]), sum(len(l["o"]) for l in traffic["links"]), len(traffic["units"]), len(probs)))
    for p in probs[:20]:
        print("  " + p)
    return 1 if (a.check and probs) else 0


if __name__ == "__main__":
    sys.exit(main())
