"""runhttp command-line interface — runs .http files using only the stdlib."""

import json
import os
import ssl
import sys
import time
import urllib.error
import urllib.request
from urllib.parse import urljoin, urlparse

from . import core

VERSION = "0.1.0"

# ---- tiny color helpers (no dep); honor --no-color at import like the Node port ----
_COLOR = (sys.stdout.isatty() and not os.environ.get("NO_COLOR")
          and "--no-color" not in sys.argv)


def _c(code, s):
    return f"\x1b[{code}m{s}\x1b[0m" if _COLOR else s


def red(s): return _c("31", s)
def green(s): return _c("32", s)
def yellow(s): return _c("33", s)
def dim(s): return _c("2", s)
def bold(s): return _c("1", s)
def cyan(s): return _c("36", s)


HELP = f"""{bold('runhttp')} — run .http files (VS Code REST Client format) from the terminal.

{bold('Usage')}
  runhttp <file.http>            Send every request in the file, in order
  runhttp <file.http> -n 2       Send only request #2 (1-based)
  runhttp <file.http> --name foo Send the request titled "foo" (### foo)
  runhttp <file.http> --list     List requests without sending
  cat req.http | runhttp         Read the file from stdin

{bold('Options')}
  -n, --request <n>   Run only the nth request (1-based)
  --name <title>      Run only the request with this ### title / # @name
  --list              Show requests (method + url + name), don't send
  --var k=v           Define/override a variable (repeatable)
  -i, --include       Print response headers too
  --json              Emit results as a JSON array
  --no-follow         Don't follow 3xx redirects (default: follow, max 5)
  --insecure          Skip TLS certificate verification
  --timeout <sec>     Per-request timeout (default 30)
  --no-color
  -v, --version
  -h, --help

{bold('Variables')}  @name = value in the file, {{{{name}}}} to use it,
            {{{{$env NAME}}}} for an env var, --var name=value to override.
{bold('Exit')}  0 all <400 · 1 an HTTP status >=400 · 2 parse/transport/usage error
"""


def fail(msg):
    sys.stderr.write(red(f"runhttp: {msg}\n"))
    sys.exit(2)


def human_size(n):
    if n < 1024:
        return f"{n} B"
    if n < 1048576:
        return f"{n / 1024:.1f} kB"
    return f"{n / 1048576:.1f} MB"


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None  # surfaces the 3xx as an HTTPError so we can follow manually


def send_once(method, url_str, headers, body, opts):
    parsed = urlparse(url_str)
    if parsed.scheme not in ("http", "https"):
        raise ValueError(f"unsupported protocol: {parsed.scheme or '(none)'}")
    data = body.encode() if body else None
    req = urllib.request.Request(url_str, data=data, method=method)
    for k, v in headers:
        req.add_header(k, v)
    handlers = [_NoRedirect()]
    if parsed.scheme == "https" and opts["insecure"]:
        ctx = ssl.create_default_context()
        ctx.check_hostname = False
        ctx.verify_mode = ssl.CERT_NONE
        handlers.append(urllib.request.HTTPSHandler(context=ctx))
    opener = urllib.request.build_opener(*handlers)
    start = time.time()
    try:
        resp = opener.open(req, timeout=opts["timeout_s"])
        status = getattr(resp, "status", None) or resp.getcode()
        reason = getattr(resp, "reason", "") or ""
        rheaders, rbody = resp.headers, resp.read()
    except urllib.error.HTTPError as e:
        status, reason, rheaders, rbody = e.code, (e.reason or ""), e.headers, e.read()
    return {"status": status, "statusText": reason or "", "headers": rheaders,
            "body": rbody.decode("utf-8", "replace"),
            "elapsedMs": int((time.time() - start) * 1000)}


def run_one(req_obj, opts):
    method, url = req_obj["method"], req_obj["url"]
    headers, body = req_obj["headers"], req_obj["body"]
    hops = []
    for i in range(opts["max_redirects"] + 1):
        res = send_once(method, url, headers, body, opts)
        hops.append({"method": method, "url": url, "status": res["status"]})
        loc = res["headers"].get("location")
        if (not opts["follow"] or res["status"] not in core.REDIRECT_CODES
                or not loc or i == opts["max_redirects"]):
            res["method"], res["url"], res["hops"] = method, url, hops
            return res
        nxt = urljoin(url, loc)
        if res["status"] == 303 or (res["status"] in (301, 302) and method not in ("GET", "HEAD")):
            method, body = "GET", None
            headers = [(k, v) for k, v in headers
                       if k.lower() not in ("content-type", "content-length")]
        url = nxt


def print_result(req_obj, res, opts):
    nm = req_obj.get("name")
    title = dim(f"   # {nm}") if nm else ""
    sys.stdout.write(f"{bold(req_obj['method'])} {req_obj['url']}{title}\n")
    hops = res["hops"]
    for idx in range(len(hops) - 1):
        sys.stdout.write(dim(f"  ↳ {hops[idx]['status']} redirect → {hops[idx + 1]['url']}\n"))
    status = res["status"]
    sc = green if status < 300 else (cyan if status < 400 else red)
    ct = (res["headers"].get("content-type") or "").split(";")[0] or "?"
    size = len(res["body"].encode("utf-8"))
    statusline = sc(f"{status} {res['statusText']}")
    sys.stdout.write(f"  {statusline} {dim('·')} {res['elapsedMs']}ms {dim('·')} {ct} {dim('·')} {human_size(size)}\n")
    if opts["include"]:
        for k, v in res["headers"].items():
            sys.stdout.write(dim(f"  {k}: {v}\n"))
    if res["body"]:
        out = res["body"]
        if "json" in ct:
            try:
                out = json.dumps(json.loads(res["body"]), indent=2, ensure_ascii=False)
            except Exception:
                pass
        sys.stdout.write("\n".join("  " + ln for ln in out.split("\n")) + "\n")


def parse_args(argv):
    opts = {"follow": True, "max_redirects": 5, "timeout_s": 30.0, "insecure": False,
            "include": False, "json": False, "list": False, "index": None,
            "name": None, "vars": {}}
    file = None
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--list":
            opts["list"] = True
        elif a == "--json":
            opts["json"] = True
        elif a in ("-i", "--include"):
            opts["include"] = True
        elif a == "--insecure":
            opts["insecure"] = True
        elif a == "--no-follow":
            opts["follow"] = False
        elif a == "--no-color":
            pass
        elif a in ("-n", "--request"):
            i += 1
            opts["index"] = int(argv[i])
        elif a == "--name":
            i += 1
            opts["name"] = argv[i]
        elif a == "--timeout":
            i += 1
            opts["timeout_s"] = float(argv[i])
        elif a == "--var":
            i += 1
            kv = argv[i] if i < len(argv) else ""
            eq = kv.find("=")
            if eq == -1:
                fail("--var needs key=value")
            opts["vars"][kv[:eq]] = kv[eq + 1:]
        elif a.startswith("-"):
            fail(f"unknown option: {a}")
        elif file is None:
            file = a
        else:
            fail(f"unexpected argument: {a}")
        i += 1
    return opts, file


def main(argv=None):
    argv = list(sys.argv[1:] if argv is None else argv)
    if "-h" in argv or "--help" in argv:
        sys.stdout.write(HELP)
        return 0
    if "-v" in argv or "--version" in argv:
        sys.stdout.write(VERSION + "\n")
        return 0
    if not argv and sys.stdin.isatty():
        sys.stdout.write(HELP)
        return 0

    opts, file = parse_args(argv)

    if file:
        try:
            with open(file, encoding="utf-8") as fh:
                text = fh.read()
        except OSError as e:
            fail(f"cannot read {file}: {e}")
    elif not sys.stdin.isatty():
        text = sys.stdin.read()
    else:
        fail("no .http file given (pass a path or pipe it in)")

    try:
        parsed = core.parse_http_file(text)
        raw_vars = dict(parsed["variables"])
        raw_vars.update(opts["vars"])
        variables = core.resolve_var_map(raw_vars, os.environ)
    except ValueError as e:
        fail(str(e))

    requests = parsed["requests"]
    if not requests:
        fail("no requests found in the file")

    if opts["list"]:
        for idx, r in enumerate(requests):
            url = r["url"]
            try:
                url = core.resolve_vars(r["url"], variables, os.environ)
            except ValueError:
                pass
            nm = dim(f"   # {r['name']}") if r.get("name") else ""
            sys.stdout.write(f"{dim(str(idx + 1).rjust(2))}  {bold(r['method'].ljust(6))} {url}{nm}\n")
        return 0

    try:
        selected = core.select_requests(requests, index=opts["index"], name=opts["name"])
    except ValueError as e:
        fail(str(e))

    had_transport_error = False
    had_http_error = False
    results = []
    for idx, sreq in enumerate(selected):
        try:
            resolved = core.resolve_request(sreq, variables, os.environ)
        except ValueError as e:
            fail(str(e))
        try:
            res = run_one(resolved, opts)
            if res["status"] >= 400:
                had_http_error = True
            if opts["json"]:
                results.append({
                    "request": {"method": resolved["method"], "url": resolved["url"], "name": resolved["name"]},
                    "status": res["status"], "statusText": res["statusText"],
                    "headers": dict(res["headers"].items()), "body": res["body"],
                    "elapsedMs": res["elapsedMs"], "redirects": len(res["hops"]) - 1,
                })
            else:
                if idx > 0:
                    sys.stdout.write("\n")
                print_result(resolved, res, opts)
        except Exception as e:
            had_transport_error = True
            if opts["json"]:
                results.append({"request": {"method": resolved["method"], "url": resolved["url"], "name": resolved["name"]}, "error": str(e)})
            else:
                if idx > 0:
                    sys.stdout.write("\n")
                sys.stdout.write(f"{bold(resolved['method'])} {resolved['url']}\n")
                sys.stderr.write(red(f"  error: {e}\n"))

    if opts["json"]:
        sys.stdout.write(json.dumps(results, indent=2, ensure_ascii=False) + "\n")
    return 2 if had_transport_error else (1 if had_http_error else 0)
