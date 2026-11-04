"""Current physical topology for live clients and reconnects, not EVPN state."""


class TopologyState:
    def __init__(self):
        self.apply({'action': 'RESET'})

    def apply(self, event):
        action = event.get('action')
        if action == 'RESET':
            self.nodes, self.links, self.configs = {}, {}, {}
            self.context = dict(action='TOPOLOGY_RUN', run_id=event.get('run_id'),
                                experiment=event.get('experiment', {}), phase='starting')
            self.status = None
            self.last_move = {}
        elif action == 'ADD_NODE':
            self.nodes[event['id']] = event
        elif action == 'DEL_NODE':
            node = event['id']
            self.nodes.pop(node, None)
            self.configs.pop(node, None)
            self.links = {key: value for key, value in self.links.items() if node not in key}
        elif action == 'ADD_LINK':
            self.links[(event['source'], event['target'])] = event
        elif action == 'DEL_LINK':
            self.links.pop((event['source'], event['target']), None)
        elif action == 'NODE_CONFIG':
            self.configs[event['id']] = event
        elif action == 'MOBILITY_STATUS':
            self.status = event
        elif action == 'TOPOLOGY_RUN':
            self.context.update(event)

    def snapshot(self):
        return ([dict(action='RESET', **{key: self.context.get(key) for key in ('run_id', 'experiment')})]
                + list(self.nodes.values()) + list(self.links.values())
                + list(self.configs.values()) + ([self.status] if self.status else [])
                + [dict(self.context)])

    def monitor_events(self, data):
        """Translate successful attachments, never planned moves or FDB guesses."""
        if data['action'] == 'MONITOR_START':
            if self.context['run_id'] != data['run_id']:
                self.last_move.clear()
            return [dict(action='TOPOLOGY_RUN', run_id=data['run_id'],
                         experiment=data.get('experiment', {}), phase='starting')]
        if data.get('run_id') != self.context['run_id']:
            return []
        events = []
        for record in data.get('records', []):
            if record.get('run_id') != self.context['run_id']:
                continue
            if record.get('kind') == 'move' and record.get('phase') == 'attached':
                host, leaf = record.get('host'), record.get('new_leaf')
                sequence = record.get('sequence', 0)
                if host not in self.nodes or leaf not in self.nodes or sequence <= self.last_move.get(host, -1):
                    continue
                self.last_move[host] = sequence
                events.append(dict(action='HOST_ATTACHED', host=host, leaf=leaf))
            elif record.get('kind') == 'experiment':
                events.append(dict(action='TOPOLOGY_RUN', phase=record['phase']))
            elif record.get('kind') == 'health' and record.get('status') == 'ended':
                events.append(dict(action='TOPOLOGY_RUN', phase='ended'))
        return events

    def attachment_events(self, host, leaf):
        old = [dict(action='DEL_LINK', source=source, target=target)
               for source, target in self.links if target == host
               and self.nodes.get(source, {}).get('type') == 'vtep' and source != leaf]
        return old + [dict(action='ADD_LINK', source=leaf, target=host)]
