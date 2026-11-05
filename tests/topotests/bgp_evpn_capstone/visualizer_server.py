"""
This process serves an HTML UI and relays Topotest events to connected
browser clients in real time.
"""
# Flask primitives:
# - Flask: creates the web application object
# - render_template: renders templates/index.html for the root page
# - request: reads incoming HTTP request payloads (JSON in this case)
# flask_socketio adds WebSocket/event-style messaging on top of Flask.
# standard library logging module used to configure Flask/Werkzeug log output
from flask import Flask, render_template, request
from flask_socketio import SocketIO, emit
from host_allocation import (
    BUILT_IN_HOSTS_PER_LEAF, MAX_ADDED_HOSTS, MAX_MOBILE_HOSTS, MOBILE_LEAVES,
)
import logging
import os
import shutil
import subprocess
import threading
import time

# suppress standard Werkzeug request logs to focus on mobility/debug messages
log = logging.getLogger('werkzeug')

# only show ERROR and above from Werkzeug (hide INFO request-per-line logs).
log.setLevel(logging.ERROR)

# create the Flask web app instance.
app = Flask(__name__)

# create a Socket.IO server bound to this Flask app
# `cors_allowed_origins="*"` allows browser clients from any origin to connect
# this is convenient during local development and containerized test runs
socketio = SocketIO(app, cors_allowed_origins="*")

# Leaves are drawn before the first test so their host controls can be used.
LEAVES = ["leaf{}".format(number) for number in range(1, 6)]

# Topology events kept so browsers that connect late (or refresh) see the graph.
event_history = [{"action": "ADD_NODE", "id": leaf, "type": "vtep"} for leaf in LEAVES]

# Hosts wanted on each leaf on top of its built-in ones. The test reads these when
# it starts, and again between moves while it holds the topology. leaf5 serves a
# different L2VNI and subnet, so it is left out, as it is from the moves.
host_counts = {leaf: 0 for leaf in LEAVES if leaf != "leaf5"}

# Set by the page's move button and collected by the test that owns the topology.
pending_move = None
last_move_poll = 0.0
MOVE_POLL_TIMEOUT_SECONDS = 3
MAX_MOVES = 1000
MAX_MOVE_INTERVAL_SECONDS = 3600

TEST_DIR = os.path.dirname(os.path.abspath(__file__))
TEST_FILE = os.path.join(TEST_DIR, "test_evpn_capstone.py")
TEST_LOG = "/tmp/visualizer_test.log"
# Time allowed for the test to collect a request and for each move to finish.
TEST_HOLD_MARGIN_SECONDS = 30
MOVE_HOLD_MARGIN_SECONDS = 10


@socketio.on('connect')
def replay_history():
    for event in event_history:
        emit('network_event', event)
    emit('network_event', {"action": "HOST_COUNTS", "counts": host_counts})

# HTTP GET / serves the visualizer page.
@app.route('/')
def index():
    # render templates/index.html and return it as the HTTP response
    return render_template('index.html', max_mobile_hosts=MAX_MOBILE_HOSTS,
                           max_added_hosts=MAX_ADDED_HOSTS)


@app.route('/route-chart')
def route_chart():
    """Serve the live BGP EVPN route chart page."""
    return render_template('route_chart.html')


@app.route('/health')
def health():
    """Basic liveness endpoint used by optional test-side startup checks."""
    return {"status": "ok"}, 200


# Container resource health, read from cgroup v2 and /proc inside the container.
CGROUP = '/sys/fs/cgroup'
# (warning, critical) thresholds, in percent.
LAB_ROUTERS = len(LEAVES) + 2  # leaves plus spine1 and spine2
HEALTH_LIMITS = {'cpu': (70, 90), 'memory': (75, 90), 'cpu_pressure': (20, 50), 'disk': (85, 95)}
_cpu_last = None  # (usage_usec, monotonic) from the previous reading
_health_cache = (0.0, None)
health_lock = threading.Lock()


def _read(path):
    with open(path) as stream:
        return stream.read().strip()


def _cpu_count():
    "CPUs the container may use: its cpu.max quota, else every CPU it can see."
    try:
        quota, period = _read(CGROUP + '/cpu.max').split()
        if quota != 'max':
            return int(quota) / int(period)
    except (OSError, ValueError):
        pass
    return os.cpu_count() or 1


def _cpu_percent():
    "Container CPU use since the previous reading, as % of the CPUs it may use."
    global _cpu_last
    usage = int(_read(CGROUP + '/cpu.stat').split('\n')[0].split()[1])
    now = time.monotonic()
    last, _cpu_last = _cpu_last, (usage, now)
    if not last or now <= last[1]:
        return None
    return round(100 * (usage - last[0]) / 1e6 / (now - last[1]) / _cpu_count(), 1)


def _memory():
    "Return (used bytes, limit bytes): the cgroup limit, else the machine's RAM."
    used = int(_read(CGROUP + '/memory.current'))
    limit = _read(CGROUP + '/memory.max')
    if limit == 'max':
        meminfo = dict(line.split(':', 1) for line in _read('/proc/meminfo').splitlines())
        limit = int(meminfo['MemTotal'].split()[0]) * 1024
    return used, int(limit)


def _cpu_pressure():
    "% of the last 10 s in which some task waited for a CPU (cgroup PSI)."
    some = _read(CGROUP + '/cpu.pressure').splitlines()[0]
    return float(dict(f.split('=') for f in some.split()[1:])['avg10'])


def _process_counts(names):
    counts = dict.fromkeys(names, 0)
    for pid in os.listdir('/proc'):
        if pid.isdigit():
            try:
                name = _read('/proc/{}/comm'.format(pid))
            except OSError:
                continue
            if name in counts:
                counts[name] += 1
    return counts


def _level(metric, value):
    if value is None:
        return 'unknown'
    warning, critical = HEALTH_LIMITS[metric]
    return 'critical' if value >= critical else 'warning' if value >= warning else 'ok'


def container_health():
    """Return CPU, memory, CPU pressure, load, disk and FRR daemon counts.

    A reading is reused for 1 s so several browsers polling do not skew the CPU
    measurement, which is taken between consecutive readings.
    """
    global _health_cache
    with health_lock:
        cached_at, cached = _health_cache
        if cached and time.monotonic() - cached_at < 1:
            return cached
        result = {'checks': {}}

        def check(name, func):
            try:
                result['checks'][name] = func()
            except (OSError, ValueError, KeyError, IndexError) as error:
                result['checks'][name] = {'level': 'unknown', 'detail': str(error)}

        def cpu():
            value = _cpu_percent()
            return {'value': value, 'unit': '%', 'level': _level('cpu', value),
                    'detail': 'of {:g} CPUs'.format(_cpu_count())}

        def memory():
            used, limit = _memory()
            value = round(100 * used / limit, 1)
            return {'value': value, 'unit': '%', 'level': _level('memory', value),
                    'detail': '{:.1f} of {:.1f} GiB'.format(used / 2**30, limit / 2**30)}

        def pressure():
            value = _cpu_pressure()
            return {'value': value, 'unit': '%', 'level': _level('cpu_pressure', value),
                    'detail': 'time tasks waited for CPU (10 s)'}

        def load():
            one = float(_read('/proc/loadavg').split()[0])
            value = round(one / (os.cpu_count() or 1), 2)
            return {'value': value, 'unit': 'per CPU', 'level': 'ok' if value < 1 else 'warning',
                    'detail': '1-min load {:.2f}'.format(one)}

        def disk():
            usage = shutil.disk_usage('/')
            value = round(100 * usage.used / usage.total, 1)
            return {'value': value, 'unit': '%', 'level': _level('disk', value),
                    'detail': '{:.0f} GiB free'.format(usage.free / 2**30)}

        def daemons():
            counts = _process_counts(('zebra', 'bgpd'))
            running = test_is_running()
            # While a test runs, every router has one zebra and one bgpd.
            short = running and min(counts.values()) < LAB_ROUTERS
            return {'value': counts['bgpd'], 'unit': 'bgpd', 'level': 'critical' if short else 'ok',
                    'detail': 'zebra {zebra}, bgpd {bgpd}; test {state}'.format(
                        state='running' if running else 'idle', **counts)}

        for name, func in (('cpu', cpu), ('memory', memory), ('cpu_pressure', pressure),
                           ('load', load), ('disk', disk), ('frr_daemons', daemons)):
            check(name, func)
        order = ['ok', 'unknown', 'warning', 'critical']
        result['level'] = max((c['level'] for c in result['checks'].values()), key=order.index)
        _health_cache = (time.monotonic(), result)
        return result


@app.route('/container-health')
def container_health_route():
    return container_health(), 200

def parse_move_request(body):
    """Return the validated move settings, or None if any are missing or out of range."""
    try:
        raw_robots = body["robots"]
        if isinstance(raw_robots, bool) or not str(raw_robots).isdigit():
            return None
        robots = int(raw_robots)
        moves = int(body["moves"])
        interval = float(body["interval"])
    except (KeyError, TypeError, ValueError):
        return None

    if not 1 <= moves <= MAX_MOVES or not 0 <= interval <= MAX_MOVE_INTERVAL_SECONDS:
        return None
    if not 1 <= robots <= len(MOBILE_LEAVES) * BUILT_IN_HOSTS_PER_LEAF + sum(host_counts.values()):
        return None
    return {"moves": moves, "interval": interval, "robots": robots}


def parse_host_change(body):
    """Return the leaf and its new added-host count, or None if the change is invalid."""
    try:
        leaf = body["leaf"]
        delta = body["delta"]
        count = host_counts[leaf] + delta
    except (KeyError, TypeError):
        return None

    if not isinstance(delta, int) or delta == 0 or not 0 <= count <= MAX_ADDED_HOSTS:
        return None
    return leaf, count


def publish_mobility_status(state, detail):
    """Send a button status to the page and keep it for browsers that connect later."""
    event = {"action": "MOBILITY_STATUS", "state": state, "detail": detail}
    event_history.append(event)
    socketio.emit('network_event', event)


def test_is_running():
    """Return True if any pytest run is active, including one started by hand."""
    return subprocess.run(["pgrep", "-f", "pytest"], stdout=subprocess.DEVNULL).returncode == 0


def watch_test(process):
    """Re-enable the button once the test started by start_test has fully exited."""
    global pending_move

    code = process.wait()
    pending_move = None
    detail = "" if code == 0 else "Test failed, see {}".format(TEST_LOG)
    publish_mobility_status("ended", detail)


def start_test(move):
    """Start the topotest to run one move request, then finish."""
    hold = TEST_HOLD_MARGIN_SECONDS + move["moves"] * (
        move["interval"] + MOVE_HOLD_MARGIN_SECONDS
    )
    env = dict(os.environ, MOBILITY_RUN_ONCE="true", MOBILITY_HOLD_SECONDS=str(hold))

    with open(TEST_LOG, "w") as log:
        process = subprocess.Popen(
            ["sudo", "-E", "pytest", "-s", TEST_FILE],
            cwd=os.path.dirname(TEST_DIR),
            env=env,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
        )
    threading.Thread(target=watch_test, args=(process,), daemon=True).start()


@app.route('/move-hosts', methods=['POST'])
def move_hosts():
    """Queue one move request, starting the test if none is holding the topology."""
    global pending_move

    move = parse_move_request(request.get_json(silent=True))
    if move is None:
        return {
            "error": "Use 1-{} robots, 1-{} moves and a 0-{}s interval".format(
                len(MOBILE_LEAVES) * BUILT_IN_HOSTS_PER_LEAF + sum(host_counts.values()), MAX_MOVES, MAX_MOVE_INTERVAL_SECONDS
            )
        }, 400
    if pending_move:
        return {"error": "A move is already queued"}, 409

    if time.monotonic() - last_move_poll <= MOVE_POLL_TIMEOUT_SECONDS:
        pending_move = move
        return {"status": "queued"}, 202

    if test_is_running():
        return {"error": "A test is still running, try again shortly"}, 409

    pending_move = move
    publish_mobility_status("starting", "Starting test")
    start_test(move)
    return {"status": "started"}, 202


@app.route('/hosts', methods=['GET', 'POST'])
def added_hosts():
    """Read the added-host counts, or change one leaf's count from the page."""
    if request.method == 'POST':
        change = parse_host_change(request.get_json(silent=True))
        if change is None:
            return {
                "error": "leaf1-leaf4 can have 0-{} added hosts".format(MAX_ADDED_HOSTS)
            }, 400
        leaf, count = change
        host_counts[leaf] = count
        socketio.emit('network_event', {"action": "HOST_COUNTS", "counts": host_counts})
    return {"counts": host_counts}, 200


@app.route('/mobility/next')
def next_move():
    """Polled by the test: return and clear any queued move request."""
    global pending_move, last_move_poll

    last_move_poll = time.monotonic()
    move = pending_move
    pending_move = None
    return {"move": move}, 200

# HTTP POST /event is called by the Topotest file to push (send) new events
@app.route('/event', methods=['POST'])
def receive_event():
    """Receive JSON from Topotest and broadcast it to all browser clients."""

    # parse request JSON body into a Python dict/list (or None if missing).
    data = request.json

    # The MAC/DAD and experiment pages are deactivated, so monitor events
    # (sent only by CLI experiment sweeps) have no page to go to.
    if isinstance(data, dict) and data.get('action', '').startswith('MONITOR_'):
        return {'status': 'ignored'}, 200

    if isinstance(data, dict):
        if data.get('action') == 'RESET':
            event_history.clear()
        elif data.get('action') not in ('PACKET_FLOW', 'ROUTE_SAMPLE', 'ROUTE_SAMPLE_RESET'):
            event_history.append(data)

    # emit one Socket.IO event named `network_event` to every connected client.
    # the frontend listens for this event and updates topology/animations.
    socketio.emit('network_event', data)

    # return a simple JSON success response and HTTP 200 status code.
    return {"status": "success"}, 200

# run this block only when the file is executed directly (not imported).
if __name__ == '__main__':
    # Print startup banner so users know where to open the UI.
    print("=========================================")
    print(" EVPN Visualizer starting on port 5000")
    print(" Open http://localhost:5000 in your browser")
    print("=========================================")

    # Start the Socket.IO development server.
    # - host='0.0.0.0' binds on all interfaces so Docker port publishing works.
    # - port=5000 is the externally mapped visualizer port.
    # - allow_unsafe_werkzeug=True permits Werkzeug in this non-production setup.
    socketio.run(app, host='0.0.0.0', port=5000, allow_unsafe_werkzeug=True)
