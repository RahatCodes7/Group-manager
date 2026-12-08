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
    return [n for n in tree.body
            if isinstance(n, ast.AsyncFunctionDef)
            and any(isinstance(d, ast.Call)
                    and getattr(getattr(d.func, "value", None), "id", "") == "app"
                    for d in n.decorator_list)]


class OffloadSourceTests(unittest.TestCase):
    def test_no_raw_db_or_bot_calls_in_async_endpoints(self):
        tree = ast.parse(inspect.getsource(appmod))
        raw = []
        for fn in _async_endpoints(tree):
            for node in ast.walk(fn):
                if not isinstance(node, ast.Call):
                    continue
                f = node.func
                if isinstance(f, ast.Attribute) and isinstance(f.value, ast.Name) and f.value.id == "db":
                    raw.append((fn.name, "db." + f.attr))
                if (isinstance(f, ast.Attribute) and isinstance(f.value, ast.Attribute)
                        and f.value.attr == "bot" and isinstance(f.value.value, ast.Name)
                        and f.value.value.id == "bot_manager"):
                    raw.append((fn.name, "bot." + f.attr))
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
