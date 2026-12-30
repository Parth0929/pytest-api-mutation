# Contributing

Bug reports and ideas are welcome. For a bug, please include the test that shows it and
the output of `pytest --api-mutation`.

To work on the code:

```
pip install -e ".[dev]"
pytest
```

- `faults.py` decides which faults are tried.
- `tape.py` records and replays replies, with one part per HTTP library.
- `plugin.py` runs the tests again, and prints the results.

Every change needs a test in `tests/`. Those tests run real pytest sessions.

Ideas that would help most: `aiohttp` support, faults for GraphQL errors, and XML replies.
