"""Regression tests: blocking DB / Telegram work must run off the event loop.

Bug: every dashboard endpoint was `async def` but called the blocking psycopg2
layer and the Telegram client directly. A slow query — or, far worse, a bot
restart (sleep + up to a 15s join) — stalled the whole loop, including
/health, which makes Render kill and restart the service in a loop.
"""
import ast
import inspect
import threading
import time
import unittest

import app as appmod


def _async_endpoints(tree):
    """Async route handlers plus `lifespan` (not decorator-marked, but async)."""
    out = []
    for n in tree.body:
        if not isinstance(n, ast.AsyncFunctionDef):
            continue
        is_route = any(isinstance(d, ast.Call)
                       and getattr(getattr(d.func, "value", None), "id", "") == "app"
                       for d in n.decorator_list)
        if is_route or n.name == "lifespan":
            out.append(n)
    return out


def _walk_own_scope(fn):
    """Yield nodes in fn's own scope, skipping nested function/class bodies.

    Nested sync generators (e.g. a StreamingResponse body) are executed by
    Starlette in a threadpool, so blocking calls inside them are fine; only
    code that runs directly in the async function must be offloaded.
    """
    _nested = (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef, ast.Lambda)
    stack = list(fn.body)
    while stack:
        node = stack.pop()
        yield node
        if isinstance(node, _nested):
            continue  # never descend into a nested scope
        for child in ast.iter_child_nodes(node):
            if isinstance(child, _nested):
                continue
            stack.append(child)


def _root_name(func):
    node = func
    while isinstance(node, ast.Attribute):
        node = node.value
    return node.id if isinstance(node, ast.Name) else None


class OffloadSourceTests(unittest.TestCase):
    def test_no_raw_db_or_bot_calls_in_async_endpoints(self):
        tree = ast.parse(inspect.getsource(appmod))
        raw = []
        for fn in _async_endpoints(tree):
            for node in _walk_own_scope(fn):
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                root = _root_name(f)
                # Any db.* / group_sync.* call — including db.conn.execute,
                # which the previous check missed because the call's value
                # is an Attribute (`db.conn`), not a bare Name (`db`).
                if root in ("db", "group_sync") and isinstance(f, ast.Attribute):
                    raw.append((fn.name, f"{root}.{f.attr}"))
                elif (root == "bot_manager" and isinstance(f, ast.Attribute)
                        and f.attr in ("start_bot", "stop_bot", "restart_bot")):
                    raw.append((fn.name, "bot_manager." + f.attr))
                elif isinstance(f, ast.Name) and f.id in ("get_rank_spam_config", "build_export"):
                    # Locally-imported blocking helpers called by bare name.
                    raw.append((fn.name, f.id))
        self.assertEqual(raw, [], f"blocking calls still on the event loop: {raw}")

    def test_helper_exists_and_is_used(self):
        self.assertTrue(callable(appmod.run_blocking))
        src = inspect.getsource(appmod)
        self.assertGreater(src.count("await run_blocking("), 100)


class OffloadBehaviourTests(unittest.TestCase):
    def test_slow_call_does_not_stall_other_requests(self):
        """A 1s blocking call must not delay an unrelated coroutine."""
        import asyncio

        def slow():
            time.sleep(1)
            return "done"

        async def main():
            loop = asyncio.get_running_loop()
            t0 = loop.time()
            task = asyncio.create_task(appmod.run_blocking(slow))
            await asyncio.sleep(0.1)          # should return almost immediately
            responsive_after = loop.time() - t0
            await task
            return responsive_after

        elapsed = asyncio.run(main())
        self.assertLess(elapsed, 0.5, f"event loop was stalled for {elapsed:.2f}s")


if __name__ == "__main__":
    unittest.main()
