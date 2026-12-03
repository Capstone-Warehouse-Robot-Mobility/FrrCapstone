"""MAC mobility sequence numbers seen by each router, from a run's saved BMP route mirrors.

usage: python3 seq_analysis.py SUITE_DIR RUN_DIR [RUN_DIR ...]   (SUITE_DIR: bgp_evpn_capstone of the anchor-groups tree)
Prints one JSON line per run.

Each router's BMP mirror holds every BGP UPDATE it received. Per router and per robot route (MAC, or MAC+IP),
a route is live from an originating leaf (the IP in its route distinguisher) while any peer still advertises it.
Counted per router, over robot MACs only:
  adverts        advertisements of robot routes received
  ties           an advertisement from leaf B arrives while leaf A's route is live with the SAME sequence number
  lower          ... with a LOWER sequence number than a live route from another leaf (the new move loses)
  resets         a robot route advertised with sequence 0 (no MAC mobility community) after this router had
                 already seen that route at a higher sequence number
  conflicts      times two or more leaves were live for one route at once; conflict_s is their total length,
                 conflict_max_s the longest, conflict_p99_s the 99th percentile. Most are harmless: the new route has
                 the higher number and wins at once, and the old one is withdrawn moments later.
  bad            conflicts in which the newest advertisement tied or lost (ties + lower), so a router could keep the
                 old leaf; bad_s, bad_max_s and bad_p99_s are how long they lasted (until only one leaf was live)
  gaps           BMP mirror losses (buffer limit): if non-zero the counts are lower bounds
Times are FRR's per-UPDATE receive timestamps (microseconds).
"""
import json
import socket
import sys
from pathlib import Path

ROBOT_MAC = '02:42:00:'


def rd_ip(rd):
    """Originating leaf from a type-1 route distinguisher (2-byte type, 4-byte IP, 2-byte number), as hex."""
    try:
        b = bytes.fromhex(rd)
        return socket.inet_ntoa(b[2:6]) if b[:2] == b'\x00\x01' else rd
    except (ValueError, TypeError):
        return str(rd)


def analyse_router(bmp_stream, raw_path, frames_path):
    live = {}      # route key -> {origin: {peer: seq}}
    best_seen = {}  # route key -> highest seq seen
    since = {}     # route key -> time the current conflict started
    bad = {}       # route key -> time the newest advertisement first tied or lost in the current conflict
    bad_durations = []
    c = dict(adverts=0, withdraws=0, ties=0, lower=0, resets=0, conflicts=0, gaps=0)
    durations = []
    with raw_path.open('rb') as raw, frames_path.open() as frames:
        for kind, _, body, received, _ in bmp_stream.iter_captured_frames(raw, frames):
            if kind != 6 or received is None:
                continue
            try:
                events = bmp_stream.decode_mirror(body)
            except Exception:  # noqa: a malformed frame is skipped, as the suite's own decoder does
                continue
            for e in events:
                if e.get('kind') == 'health':
                    c['gaps'] += 1
                    continue
                mac = e.get('mac') or ''
                if not mac.startswith(ROBOT_MAC):
                    continue
                key = (mac, e.get('ip'))
                origin, peer = rd_ip(e.get('rd')), e.get('peer_id')
                t = e.get('source_timestamp') or received
                routes = live.setdefault(key, {})
                before = sum(1 for o in routes.values() if o)
                if e.get('operation') == 'withdraw':
                    c['withdraws'] += 1
                    routes.get(origin, {}).pop(peer, None)
                else:
                    seq = e.get('mobility_sequence') or 0
                    c['adverts'] += 1
                    others = [s for o, peers in routes.items() if o != origin and peers for s in peers.values()]
                    if others:
                        top = max(others)
                        if seq == top:
                            c['ties'] += 1
                        elif seq < top:
                            c['lower'] += 1
                        if seq <= top and key not in bad:
                            bad[key] = t
                    if seq == 0 and best_seen.get(key, 0) > 0:
                        c['resets'] += 1
                    best_seen[key] = max(best_seen.get(key, 0), seq)
                    routes.setdefault(origin, {})[peer] = seq
                after = sum(1 for o in routes.values() if o)
                if before < 2 <= after:
                    since[key] = t
                    c['conflicts'] += 1
                elif before >= 2 > after and key in since:
                    durations.append(max(0.0, t - since.pop(key)))
                if after < 2 and key in bad:
                    bad_durations.append(max(0.0, t - bad.pop(key)))
    durations.sort()
    c['conflict_s'] = round(sum(durations), 3)
    c['conflict_max_s'] = round(durations[-1], 3) if durations else 0.0
    c['conflict_p99_s'] = round(durations[int(0.99 * (len(durations) - 1))], 3) if durations else 0.0
    c['open_at_end'] = len(since)
    bad_durations.sort()
    c['bad'] = len(bad_durations) + len(bad)
    c['bad_s'] = round(sum(bad_durations), 3)
    c['bad_max_s'] = round(bad_durations[-1], 3) if bad_durations else 0.0
    c['bad_p99_s'] = round(bad_durations[int(0.99 * (len(bad_durations) - 1))], 3) if bad_durations else 0.0
    c['bad_open_at_end'] = len(bad)
    return c


def main():
    suite = Path(sys.argv[1])
    sys.path[:0] = [str(suite / 'collectors'), str(suite / 'lab'), str(suite)]
    import bmp_stream
    for run in sys.argv[2:]:
        run = Path(run)
        per = {}
        for raw in sorted(run.glob('*.bmp')):
            if raw.stem.startswith('spine'):
                continue  # spines only pass routes on; the leaves and anchors are where moves are ordered
            per[raw.stem] = analyse_router(bmp_stream, raw, Path(str(raw) + '.frames'))
        total = {k: sum(r[k] for r in per.values()) for k in ('adverts', 'ties', 'lower', 'resets', 'conflicts', 'bad', 'gaps', 'open_at_end', 'bad_open_at_end')}
        total['bad_s'] = round(sum(r['bad_s'] for r in per.values()), 3)
        total['bad_max_s'] = max((r['bad_max_s'] for r in per.values()), default=0)
        total['bad_p99_s_worst'] = max((r['bad_p99_s'] for r in per.values()), default=0)
        total['conflict_s'] = round(sum(r['conflict_s'] for r in per.values()), 3)
        total['conflict_max_s'] = max((r['conflict_max_s'] for r in per.values()), default=0)
        total['conflict_p99_s_worst'] = max((r['conflict_p99_s'] for r in per.values()), default=0)
        print(json.dumps(dict(run=run.name, total=total, per_router=per)), flush=True)


if __name__ == '__main__':
    main()
