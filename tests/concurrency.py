"""Shared helper for real-thread tests (use with `@pytest.mark.django_db(transaction=True)`)."""
import threading

from django.db import connection


def run_concurrently(calls):
    """Run each zero-arg callable in its own thread after a shared barrier; return results in order."""
    barrier = threading.Barrier(len(calls))
    results = [None] * len(calls)

    def worker(i, call):
        try:
            barrier.wait(timeout=10)
            results[i] = call()
        except BaseException as exc:  # surfaced by the assertions below
            results[i] = exc
        finally:
            connection.close()

    threads = [threading.Thread(target=worker, args=(i, c)) for i, c in enumerate(calls)]
    for t in threads:
        t.start()
    for t in threads:
        t.join(timeout=30)
    assert not any(t.is_alive() for t in threads), "worker hung (deadlock?)"
    for r in results:
        assert not isinstance(r, BaseException), repr(r)
    return results
