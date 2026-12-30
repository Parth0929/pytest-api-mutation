# pytest-api-mutation

**Mutation testing for API tests.** Your API tests pass. Would they still pass if the API
were wrong?

This pytest plugin breaks the JSON replies that your tests receive, one fault at a time,
and runs each test again. If a test still passes when the price is wrong, nothing is
checking the price.

```
pytest --api-mutation
```

```
PASSES WHATEVER THE API RETURNS  example/test_shop.py::test_health  (5 faults, none noticed)
GET /orders/{id}
  not checked    $.currency
  not checked    $.items[].price
  presence only  $.total
5 of 18 response parts are checked (28%)
```

You don't change your tests. It is most useful for tests you didn't write yourself,
such as tests written by an AI assistant, which can look thorough and check little.

## Install

```
pip install .
```

It needs Python 3.10 or newer and pytest 8 or newer. It works with:

- `requests`, `httpx` and `httpx2`, including async clients
- the test clients of FastAPI, Flask, Django and Django REST framework
- mocks made with `responses` or `respx`

## Try the example

```
pip install ".[dev]"
pytest example --api-mutation --api-mutation-html=report.html
```

All three tests pass. Open `report.html` to see what they miss.

## What it does

1. Runs each test as usual, and remembers the replies it received.
2. Runs each passing test once more with the same replies, to be sure it can repeat.
3. Runs it again for each fault: a value changed, a field removed, a list emptied, or
   the status changed to 500.
4. Reports every part of a reply that no test noticed.

A part is **checked** if a test fails when its value is wrong. It is **presence only** if
tests fail when it is missing but not when it is wrong.

**No request is sent twice.** The extra runs use the remembered replies, so the API gets
the same traffic as a normal run. Anything else a test does, such as writing to a
database or a file, does happen again each time.

## Options

| Option | Meaning |
| --- | --- |
| `--api-mutation` | Turn it on |
| `--api-mutation-live` | Send the requests again on each run. Use it only for mocks, an app under test in the same process, or an API where repeated requests are safe |
| `--api-mutation-max N` | Faults to try per test (50) |
| `--api-mutation-fail-under PCT` | Fail if less than this share of parts is checked |
| `--api-mutation-html FILE`, `--api-mutation-json FILE` | Write a report |

## Limits

- Not every field needs a test. Use the list to find surprises, not to reach 100%.
- Only the first entry of a list is changed.
- Tests that make a new random URL on each run, or that insist on their mock being
  called, can't be replayed. They are listed, and may work with `--api-mutation-live`.
- Tests of your own app that check the database after a request also need `--api-mutation-live`,
  because a replay doesn't reach the app.
- Streamed replies, `aiohttp` and `urllib` are not covered yet.
- It works with `pytest-xdist`. It can't be combined with `--pdb` and hasn't been tested
  with `pytest-rerunfailures`.

## Related tools

[mutmut](https://github.com/boxed/mutmut) and similar tools change your source code.
This one changes the data coming in, so it also works when you test an API whose code
you don't have. [Schemathesis](https://github.com/schemathesis/schemathesis) tests the
API itself; this tests your tests.

## License and authorship

MIT license. Copyright (c) 2026 Partheshkumar Patel.

Started and maintained by Partheshkumar Patel, a QA automation tester. The first version
was written by Claude, an AI assistant, at Partheshkumar's request.
