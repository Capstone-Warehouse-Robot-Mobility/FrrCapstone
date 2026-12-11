"""One row per plane-failover run (campaign/failover.sh): how long the victim plane lost its data path
and its routes, how fast the backup stood in and stood down, and whether the healthy plane noticed.

usage: python3 campaign/failover_summary.py OUT   (OUT as given to failover.sh)"""
import json
import re
import sys
from pathlib import Path


def rows(out):
    out = Path(out)
    for line in (out / 'failover-results.txt').read_text().splitlines():
        if not line.startswith('### '):
            continue
        fields = dict(re.findall(r'(\w+)=(\S+)', line))
        label = line.split()[1]
        run = next((w for w in line.split() if re.fullmatch(r'[0-9a-f]{12}', w)), None)
        path = out / 'runs' / str(run) / 'scenarios.json'
        if not run or not path.exists():
            yield dict(label=label, run=run, error='no scenarios.json')
            continue
        r = json.loads(path.read_text())['plane-failover']
        victim = r['planes'][str(r['victim_plane'])]
        healthy = [v for k, v in r['planes'].items() if not v['victim']]
        fault = r['fault_at_s']
        ctl = {what: round(t - fault, 2) for t, plane, what in r['controller']
               if plane == r['victim_plane'] and what in ('detected', 'activated')}
        ctl.update({what: round(t - r['restored_at_s'], 2) for t, plane, what in r['controller']
                    if plane == r['victim_plane'] and what in ('deactivated', 'failback-timeout')})
        ping = r['underlay_ping']
        yield dict(
            label=label, run=run, planes=int(fields['planes']), spines=int(fields['spines']),
            backup=fields['backup'] == '1', fail_one=fields['fail_one'] == '1', gr=fields['gr'] == '1',
            hosts=int(fields['hosts']), down_s=float(fields['down']),
            # Underlay (VTEP to VTEP): the path every VXLAN packet of the plane takes.
            underlay_longest_gap_s=max((p['longest_gap_s'] for p in ping.values()), default=None),
            underlay_lost=sum(p['lost'] or 0 for p in ping.values()),
            # Routes: share of the victim plane's remote entries still right while the links were down.
            # Remote MACs the first victim leaf's kernel deleted after the cut, and for how long.
            remote_fdb_lost=r.get('remote_fdb_lost'),
            victim_lowest_correct_while_down=victim['lowest_correct_while_down'],
            victim_converged_s=victim['converged_s'],
            healthy_converged_s=[v['converged_s'] for v in healthy],
            controller_s=ctl,
            healthy_routes_from_backup=r['healthy_plane_routes_from_backup'],
            healthy_session_drops={k: v for k, v in r['session_drops'].items()
                                   if k in sum((v['leaves'] for v in healthy), [])},
            spine_bgpd_cpu_s=r['bgpd_cpu_s'], all_correct=r['all_correct'])


if __name__ == '__main__':
    print(json.dumps(list(rows(sys.argv[1])), indent=1))
