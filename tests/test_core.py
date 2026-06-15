import pytest

from runhttp import core

SAMPLE = """@host = https://api.example.com
@token = abc123

### Get users
# a comment
GET {{host}}/users
Authorization: Bearer {{token}}
Accept: application/json

### Create user
POST {{host}}/users
Content-Type: application/json

{
  "name": "Ada",
  "tag": "#1"
}

###
example.com/ping
"""


def test_parse_request_line():
    assert core.parse_request_line("GET https://x/y HTTP/1.1") == {"method": "GET", "url": "https://x/y"}
    assert core.parse_request_line("post https://x/y") == {"method": "POST", "url": "https://x/y"}
    assert core.parse_request_line("https://x/y") == {"method": "GET", "url": "https://x/y"}


def test_parse_http_file():
    p = core.parse_http_file(SAMPLE)
    variables, requests = p["variables"], p["requests"]
    assert variables["host"] == "https://api.example.com"
    assert variables["token"] == "abc123"
    assert len(requests) == 3

    assert requests[0]["name"] == "Get users"
    assert requests[0]["method"] == "GET"
    assert requests[0]["url"] == "{{host}}/users"
    assert requests[0]["headers"] == [["Authorization", "Bearer {{token}}"], ["Accept", "application/json"]]
    assert requests[0]["body"] is None

    assert requests[1]["method"] == "POST"
    assert requests[1]["name"] == "Create user"
    assert '"name": "Ada"' in requests[1]["body"]
    assert '"tag": "#1"' in requests[1]["body"]  # '#' inside a body is NOT a comment

    assert requests[2]["method"] == "GET"        # bare URL -> GET
    assert requests[2]["url"] == "example.com/ping"


def test_name_metadata():
    p = core.parse_http_file("# @name ping\nGET https://x/ping\n")
    assert p["requests"][0]["name"] == "ping"


def test_resolve_vars():
    assert core.resolve_vars("{{host}}/x", {"host": "h"}, {}) == "h/x"
    assert core.resolve_vars("Bearer {{$env TOK}}", {}, {"TOK": "secret"}) == "Bearer secret"
    with pytest.raises(ValueError):
        core.resolve_vars("{{nope}}", {}, {})
    with pytest.raises(ValueError):
        core.resolve_vars("{{$env MISSING}}", {}, {})


def test_resolve_var_map():
    m = core.resolve_var_map({"host": "https://x", "base": "{{host}}/api", "url": "{{base}}/v1"}, {})
    assert m["url"] == "https://x/api/v1"


def test_resolve_var_map_cycle():
    with pytest.raises(ValueError):
        core.resolve_var_map({"a": "{{b}}", "b": "{{a}}"}, {})


def test_resolve_request():
    p = core.parse_http_file(SAMPLE)
    r = core.resolve_request(p["requests"][0], {"host": "https://h", "token": "t0ken"}, {})
    assert r["url"] == "https://h/users"
    assert r["headers"][0] == ["Authorization", "Bearer t0ken"]


def test_select_requests():
    reqs = core.parse_http_file(SAMPLE)["requests"]
    assert core.select_requests(reqs, index=2)[0]["name"] == "Create user"
    assert core.select_requests(reqs, name="Get users")[0]["method"] == "GET"
    assert len(core.select_requests(reqs)) == 3
    with pytest.raises(ValueError):
        core.select_requests(reqs, index=9)
    with pytest.raises(ValueError):
        core.select_requests(reqs, name="nope")
