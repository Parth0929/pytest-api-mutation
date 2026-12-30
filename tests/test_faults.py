from pytest_api_mutation.faults import CHANGED, EMPTIED, REMOVED, STATUS, Fault, faults_for
from pytest_api_mutation.results import CHECKED, MISSED, PRESENCE, Results, endpoint


def test_every_part_of_a_response_gets_faults():
    found = {(f.kind, f.field) for f in faults_for({"id": 1, "tags": [{"a": None}, {"a": 2}], "e": {}})}
    assert found == {(STATUS, "$"), (CHANGED, "$.id"), (REMOVED, "$.id"), (EMPTIED, "$.tags"),
                     (CHANGED, "$.tags[].a"), (REMOVED, "$.tags[].a")}


def test_faults_change_only_their_field_and_not_the_original():
    data = {"n": 1, "ok": True, "s": "a", "list": [1, 2]}
    assert Fault(CHANGED, ("n",)).apply(data) == data | {"n": 2}
    assert Fault(CHANGED, ("ok",)).apply(data) == data | {"ok": False}
    assert Fault(CHANGED, ("s",)).apply(data) == data | {"s": "ax"}
    assert Fault(EMPTIED, ("list",)).apply(data) == data | {"list": []}
    assert Fault(REMOVED, ("n",)).apply(data) == {"ok": True, "s": "a", "list": [1, 2]}
    assert data == {"n": 1, "ok": True, "s": "a", "list": [1, 2]}


def test_a_field_that_is_gone_is_left_alone():
    assert Fault(CHANGED, ("a", "b")).apply({"a": None}) == {"a": None}


def test_similar_urls_are_grouped():
    assert endpoint("GET", "https://x.test/users/42/posts?page=2") == "GET /users/{id}/posts"


def test_one_test_that_checks_a_field_is_enough():
    def trial(test, kind, noticed):
        return {"test": test, "endpoint": "GET /", "field": "$.a", "kind": kind, "noticed": noticed}
    results = Results([trial("one", CHANGED, False), trial("one", REMOVED, True)])
    assert results.endpoints() == {"GET /": {"$.a": PRESENCE}}
    results.trials.append(trial("two", CHANGED, True))
    assert results.endpoints() == {"GET /": {"$.a": CHECKED}}
    assert Results([trial("one", CHANGED, False)]).endpoints() == {"GET /": {"$.a": MISSED}}
