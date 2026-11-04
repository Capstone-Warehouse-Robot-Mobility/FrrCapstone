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
import logging
import os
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
MAX_ADDED_HOSTS = 8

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

CGROUP_DIR = "/sys/fs/cgroup"
HIGH_USAGE_PERCENT = 90
# Last CPU reading, used to work out usage since the previous request.
last_cpu_sample = None
last_cpu_percent = 0.0


@socketio.on('connect')
def replay_history():
    for event in event_history:
        emit('network_event', event)
    emit('network_event', {"action": "HOST_COUNTS", "counts": host_counts})

# HTTP GET / serves the visualizer page.
@app.route('/')
def index():
    # render templates/index.html and return it as the HTTP response
    return render_template('index.html')


@app.route('/route-chart')
def route_chart():
    """Serve the live BGP EVPN route chart page."""
    return render_template('route_chart.html')


@app.route('/health')
def health():
    """Basic liveness endpoint used by optional test-side startup checks."""
    return {"status": "ok"}, 200

def parse_move_request(body):
    """Return the validated move settings, or None if any are missing or out of range."""
    try:
        moves = int(body["moves"])
        interval = float(body["interval"])
    except (KeyError, TypeError, ValueError):
        return None

    if not 1 <= moves <= MAX_MOVES or not 0 <= interval <= MAX_MOVE_INTERVAL_SECONDS:
        return None
    return {"moves": moves, "interval": interval}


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
            "error": "Use 1-{} moves and a 0-{}s interval".format(
                MAX_MOVES, MAX_MOVE_INTERVAL_SECONDS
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

def read_cgroup(name):
    """Return the text of one cgroup file for this container."""
    with open(os.path.join(CGROUP_DIR, name)) as cgroup_file:
        return cgroup_file.read().strip()


def cgroup_stat(name, key):
    """Return one integer field from a cgroup stat file."""
    for line in read_cgroup(name).splitlines():
        field, value = line.split()
        if field == key:
            return int(value)
    return 0


def container_cpu_percent():
    """Return CPU use since the last reading, where 100 means every CPU is busy."""
    global last_cpu_sample, last_cpu_percent

    now = time.monotonic()
    usage = cgroup_stat("cpu.stat", "usage_usec")
    if last_cpu_sample:
        elapsed = now - last_cpu_sample[0]
        # Several open pages share this reading, so skip very short gaps.
        if elapsed < 1:
            return last_cpu_percent
        used = (usage - last_cpu_sample[1]) / 1000000
        last_cpu_percent = 100 * used / (elapsed * os.cpu_count())
    last_cpu_sample = (now, usage)
    return last_cpu_percent


def container_memory():
    """Return (used, limit) in bytes, using the same used figure as docker stats."""
    used = int(read_cgroup("memory.current")) - cgroup_stat("memory.stat", "inactive_file")
    limit = read_cgroup("memory.max")
    if limit == "max":
        with open("/proc/meminfo") as meminfo:
            limit = int(meminfo.readline().split()[1]) * 1024
    return used, int(limit)


def count_frr_daemons():
    """Return how many FRR daemons are running across all routers in the test."""
    output = subprocess.run(
        ["pgrep", "-c", "-f", "/usr/lib/frr/"], stdout=subprocess.PIPE, text=True
    ).stdout
    return int(output)


@app.route('/container-health')
def container_health():
    """Report this container's resource use for the route chart page."""
    cpu = container_cpu_percent()
    memory_used, memory_limit = container_memory()
    memory = 100 * memory_used / memory_limit
    return {
        "healthy": cpu < HIGH_USAGE_PERCENT and memory < HIGH_USAGE_PERCENT,
        "cpu_percent": round(cpu, 1),
        "cpu_count": os.cpu_count(),
        "memory_percent": round(memory, 1),
        "memory_used": memory_used,
        "memory_limit": memory_limit,
        "processes": int(read_cgroup("pids.current")),
        "frr_daemons": count_frr_daemons(),
    }, 200

# HTTP POST /event is called by the Topotest file to push (send) new events
@app.route('/event', methods=['POST'])
def receive_event():
    """Receive JSON from Topotest and broadcast it to all browser clients."""

    # parse request JSON body into a Python dict/list (or None if missing).
    data = request.json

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
    