# Locust runs in a separate process so gevent never patches the API or Celery worker.
import json
import sys
import time
from pathlib import Path

import gevent
from locust import HttpUser, between, task
from locust.env import Environment


def main():
    config = json.load(sys.stdin)

    class LoadUser(HttpUser):
        host = config["base_url"]
        wait_time = between(0.8, 1.2)

        @task
        def measure(self):
            self.client.trust_env = False
            with self.client.get(
                config["path"],
                headers=config["headers"],
                allow_redirects=False,
                catch_response=True,
                name="measured endpoint",
                timeout=5,
            ) as response:
                if response.status_code == config["expected_status"]:
                    response.success()
                else:
                    response.failure(f"Unexpected status: {response.status_code}")

    env = Environment(user_classes=[LoadUser], stop_timeout=0)
    runner = env.create_local_runner()
    start = time.monotonic()
    runner.start(config["users"], spawn_rate=min(config["users"], 10))
    gevent.sleep(config["seconds"])
    runner.quit()
    seconds = time.monotonic() - start
    totals = env.stats.total
    metrics = {
        "requests": totals.num_requests,
        "users": config["users"],
        "seconds": round(seconds, 2),
        "requests_per_second": round(totals.num_requests / seconds, 2),
        "p95_ms": totals.get_response_time_percentile(0.95) or 0,
        "error_rate_percent": round(totals.num_failures * 100 / max(totals.num_requests, 1), 2),
    }
    Path(sys.argv[1]).write_text(json.dumps(metrics), encoding="utf-8")


if __name__ == "__main__":
    main()
