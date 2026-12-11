"""Cold embedding model initialization must be single-flight across threads."""

import subprocess
import sys


def test_concurrent_first_queries_construct_one_embedder():
    # A separate interpreter guarantees a cold cache without touching the model
    # used by other tests. The slow stand-in exposes the constructor race.
    script = """
from concurrent.futures import ThreadPoolExecutor
from threading import Barrier, Lock
from time import sleep
import app.crops.embeddings as embeddings

started = Barrier(5)
counter_lock = Lock()
constructed = 0

class SlowEmbedder:
    def __init__(self):
        global constructed
        with counter_lock:
            constructed += 1
        sleep(0.1)

embeddings.E5SmallEmbedder = SlowEmbedder

def load(_):
    started.wait()
    return embeddings.get_embedder()

with ThreadPoolExecutor(max_workers=5) as pool:
    instances = list(pool.map(load, range(5)))

assert constructed == 1, f'{constructed} concurrent constructors ran'
assert len({id(instance) for instance in instances}) == 1
"""
    result = subprocess.run(
        [sys.executable, "-c", script],
        capture_output=True,
        text=True,
        timeout=15,
        check=False,
    )
    assert result.returncode == 0, result.stderr
