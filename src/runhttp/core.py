"""runhttp core — pure parsing + variable resolution for .http files
(the VS Code REST Client format).

No fs, no clock, no network: everything here is a pure function of its text
input, identical to the Node port and fully unit-testable. The CLI layer is
what actually opens files and sends requests.
"""

import re

HTTP_METHODS = {"GET", "POST", "PUT", "DELETE", "PATCH", "HEAD", "OPTIONS", "TRACE"}
REDIRECT_CODES = {301, 302, 303, 307, 308}

_VAR_RE = re.compile(r"\{\{\s*([^}]+?)\s*\}\}")
_ENV_RE = re.compile(r"^\$(?:env|processEnv|dotenv)\s+(.+)$")
_VARDEF_RE = re.compile(r"^@([A-Za-z0-9_.-]+)\s*=\s*(.*)$")
_NAME_RE = re.compile(r"^(?:#+|//)\s*@name\s+(.+)$")
_CONT_RE = re.compile(r"^\s+[?&]")


def parse_request_line(line):
    """Parse "GET https://x HTTP/1.1" (or a bare URL) into {method, url}."""
    parts = line.strip().split()
    if len(parts) >= 2 and parts[0].upper() in HTTP_METHODS:
        return {"method": parts[0].upper(), "url": parts[1]}
    return {"method": "GET", "url": parts[0] if parts else ""}


def _parse_request_lines(lines):
    request_line = lines[0].strip()
    i = 1
    while i < len(lines) and _CONT_RE.match(lines[i]):
        request_line += lines[i].strip()
        i += 1
    rl = parse_request_line(request_line)

    headers = []
    while i < len(lines):
        line = lines[i]
        t = line.strip()
        if t == "":
            i += 1
            break
        if t.startswith("#") or t.startswith("//"):
            i += 1
            continue
        ci = line.find(":")
        if ci == -1:
            i += 1
            continue
        k = line[:ci].strip()
        v = line[ci + 1:].strip()
        if k:
            headers.append([k, v])
        i += 1

    body = "\n".join(lines[i:])
    body = re.sub(r"^\s*\n", "", body)
    body = re.sub(r"\s+$", "", body)
    return {"method": rl["method"], "url": rl["url"], "headers": headers,
            "body": body or None}


def parse_http_file(text):
    """Parse a whole .http file into ``{"variables", "requests"}``.

    - ``###`` separates requests; trailing text on that line names the next one.
    - ``# @name foo`` inside a block also names the request (takes precedence).
    - ``@key = value`` lines (before a request line) are file variables.
    - ``#`` / ``//`` lines are comments.

    url/headers/body still contain ``{{placeholders}}`` — resolution is separate.
    """
    lines = re.split(r"\r?\n", str(text))
    variables = {}
    blocks = []
    current = None
    for line in lines:
        if line.startswith("###"):
            if current is not None:
                blocks.append(current)
            name = re.sub(r"^#+", "", line).strip() or None
            current = {"sepName": name, "lines": []}
        else:
            if current is None:
                current = {"sepName": None, "lines": []}
            current["lines"].append(line)
    if current is not None:
        blocks.append(current)

    requests = []
    for block in blocks:
        meta_name = None
        req_lines = []
        for line in block["lines"]:
            t = line.strip()
            if not req_lines and t == "":
                continue
            if not req_lines and (t.startswith("#") or t.startswith("//")):
                m = _NAME_RE.match(t)
                if m:
                    meta_name = m.group(1).strip()
                continue
            if not req_lines and re.match(r"^@[A-Za-z_]", t):
                vm = _VARDEF_RE.match(t)
                if vm:
                    variables[vm.group(1)] = vm.group(2).strip()
                continue
            req_lines.append(line)
        if not req_lines:
            continue
        req = _parse_request_lines(req_lines)
        req["name"] = meta_name or block["sepName"] or None
        requests.append(req)
    return {"variables": variables, "requests": requests}


def resolve_vars(s, variables, env):
    """Substitute ``{{var}}`` and ``{{$env NAME}}`` placeholders. Raises
    ``ValueError`` on an undefined reference so a typo never reaches the wire.
    """
    def repl(m):
        expr = m.group(1).strip()
        em = _ENV_RE.match(expr)
        if em:
            name = em.group(1).strip()
            if env is not None and env.get(name) is not None:
                return env[name]
            raise ValueError("undefined environment variable: " + name)
        if variables is not None and variables.get(expr) is not None:
            return variables[expr]
        raise ValueError("undefined variable: " + expr)
    return _VAR_RE.sub(repl, str(s))


def resolve_var_map(raw_vars, env):
    """Resolve a raw variable map (values may reference other variables) to a
    flat map of final strings. Iterates to a fixpoint; raises on undefined refs
    or cycles.
    """
    resolved = {}
    pending = set(raw_vars.keys())
    max_passes = len(pending) + 5
    passes = 0
    while pending and passes < max_passes:
        passes += 1
        progress = False
        for k in list(pending):
            try:
                resolved[k] = resolve_vars(raw_vars[k], resolved, env)
                pending.discard(k)
                progress = True
            except ValueError:
                pass
        if not progress:
            break
    if pending:
        for k in pending:
            resolve_vars(raw_vars[k], resolved, env)
        raise ValueError("circular variable reference: " + ", ".join(sorted(pending)))
    return resolved


def resolve_request(req, variables, env):
    """Resolve every placeholder in a single request."""
    return {
        "name": req.get("name"),
        "method": req["method"],
        "url": resolve_vars(req["url"], variables, env),
        "headers": [[resolve_vars(k, variables, env), resolve_vars(v, variables, env)]
                    for k, v in req["headers"]],
        "body": resolve_vars(req["body"], variables, env) if req.get("body") is not None else None,
    }


def select_requests(requests, index=None, name=None):
    """Pick which requests to run. ``index`` is 1-based; ``name`` matches the
    request's name. With neither, returns all. Raises if not found.
    """
    if index is not None:
        if index < 1 or index > len(requests):
            raise ValueError("no request #%d (file has %d)" % (index, len(requests)))
        return [requests[index - 1]]
    if name is not None:
        matches = [r for r in requests if r.get("name") == name]
        if not matches:
            raise ValueError('no request named "%s"' % name)
        return matches
    return requests
