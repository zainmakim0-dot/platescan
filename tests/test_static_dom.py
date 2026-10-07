"""Native DOM child calls, checked on disk.

el.replaceChildren / append / prepend / after / before / replaceWith take nodes and strings
only: an array becomes its comma-joined text and null becomes the word "null". h(), fill()
and add() in ui.js flatten arrays and skip null/false, so anything that may be null, false or
an array goes through them. This scans every module for native calls given such an argument:
a ternary or && with a null/false/array branch, an array literal, or a call to a function in
the same module (or ui.js) that can return null or an array.
"""
import re
import sys
from pathlib import Path

STATIC = Path(__file__).parent.parent / "platescan" / "static"
JS = sorted((STATIC / "js").rglob("*.js"))
NATIVE = ("replaceChildren", "append", "prepend", "after", "before", "replaceWith")
# URLSearchParams / FormData have an append() of their own.
NOT_DOM = {"params", "fd", "searchParams", "form", "body", "data"}


def _strip(src: str) -> str:
    """Comments removed and string/template contents blanked (lengths kept), so brackets
    and keywords inside text don't count. ${...} inside templates is kept as code."""
    out, i, n = [], 0, len(src)
    stack = []  # open template literals, by brace depth at their ${
    depth = 0
    while i < n:
        c = src[i]
        if stack and c == "}" and depth == stack[-1]:
            stack.pop()
            out.append(c)
            i += 1
            i = _template(src, i, out, stack, lambda: depth)
            continue
        if c == "/" and src.startswith("//", i):
            j = src.find("\n", i)
            j = n if j < 0 else j
            out.append(" " * (j - i))
            i = j
        elif c == "/" and src.startswith("/*", i):
            j = src.find("*/", i + 2)
            j = n if j < 0 else j + 2
            out.append(re.sub(r"[^\n]", " ", src[i:j]))
            i = j
        elif c in "'\"":
            j = i + 1
            while j < n and src[j] != c:
                j += 2 if src[j] == "\\" else 1
            out.append(c + " " * (j - i - 1) + c)
            i = j + 1
        elif c == "`":
            out.append(c)
            i = _template(src, i + 1, out, stack, lambda: depth)
        else:
            if c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
            out.append(c)
            i += 1
    return "".join(out)


def _template(src, i, out, stack, depth):
    n = len(src)
    while i < n:
        c = src[i]
        if c == "\\":
            out.append("  ")
            i += 2
        elif c == "`":
            out.append(c)
            return i + 1
        elif src.startswith("${", i):
            out.append("${")
            stack.append(depth())
            return i + 2
        else:
            out.append("\n" if c == "\n" else " ")
            i += 1
    return i


def _close(code: str, start: int) -> int:
    """Index of the bracket closing the one at `start`."""
    depth = 0
    for j in range(start, len(code)):
        if code[j] in "([{":
            depth += 1
        elif code[j] in ")]}":
            depth -= 1
            if depth == 0:
                return j
    return len(code)


def _split_args(args: str) -> list[str]:
    parts, depth, cur = [], 0, []
    for c in args:
        if c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        if c == "," and depth == 0:
            parts.append("".join(cur))
            cur = []
        else:
            cur.append(c)
    parts.append("".join(cur))
    return [p.strip() for p in parts if p.strip()]


def _top_level(arg: str) -> str:
    """The argument with every bracketed group emptied: only its top-level operators remain."""
    out, depth = [], 0
    for c in arg:
        if c in "([{":
            if depth == 0:
                out.append(c)
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                out.append(c)
        elif depth == 0:
            out.append(c)
    return "".join(out)


NULLISH_BRANCH = re.compile(r"(\?|:)\s*(null|undefined|false|\[\])(?=\s*(:|$))|(\?|:)\s*\[")


def _nullable_functions(code: str) -> set[str]:
    """Functions declared in this code that may return null/undefined/false or an array."""
    names = set()
    for m in re.finditer(r"\bfunction\s+([A-Za-z_$][\w$]*)\s*\(", code):
        open_paren = m.end() - 1
        brace = code.find("{", _close(code, open_paren))
        if brace < 0:
            continue
        body = code[brace:_close(code, brace) + 1]
        # nested functions' returns are theirs, not this one's
        inner = re.sub(r"=>\s*\{", "=>{", body)
        if re.search(r"\breturn\s*(null|undefined|false|\[|;|\})", inner):
            names.add(m.group(1))
    return names


UI_NULLABLE = _nullable_functions(_strip((STATIC / "js" / "ui.js").read_text()))


def _offences():
    found = []
    for path in JS:
        code = _strip(path.read_text())
        nullable = _nullable_functions(code) | UI_NULLABLE
        for m in re.finditer(r"([\w$\]\)]+)\s*\.\s*(" + "|".join(NATIVE) + r")\s*\(", code):
            receiver, method = m.group(1), m.group(2)
            if receiver in NOT_DOM or (method == "append" and receiver.endswith("Params")):
                continue
            open_paren = m.end() - 1
            args = code[open_paren + 1:_close(code, open_paren)]
            for arg in _split_args(args):
                if arg.startswith("..."):
                    continue
                top = _top_level(arg)
                bad = None
                if arg.startswith("["):
                    bad = "array literal"
                elif "&&" in top and "?" not in top:
                    bad = "&& can give false"
                elif "?" in top and NULLISH_BRANCH.search(top.replace("?.", "")):
                    bad = "a ternary branch is null/false/array"
                else:
                    call = re.match(r"^([A-Za-z_$][\w$]*)\s*\(", arg)
                    if call and call.group(1) in nullable and _close(arg, call.end() - 1) == len(arg) - 1:
                        bad = f"{call.group(1)}() can return null or an array"
                if bad:
                    line = code.count("\n", 0, m.start()) + 1
                    found.append(f"{path.relative_to(STATIC)}:{line} .{method}(): {bad}: {arg[:60]!r}")
    return found


def test_native_dom_calls_get_no_null_or_arrays():
    assert _offences() == []


def test_scanner_catches_the_known_shapes(tmp_path, monkeypatch):
    # The scanner itself: each of these would print "null", "false" or a joined array.
    src = """
    function maybe(x) { if (!x) return null; return h('p'); }
    function always() { return h('p'); }
    el.replaceChildren(a, maybe(s));
    el.append('x', admin ? [' ', h('a')] : null);
    el.prepend(ok && h('b'));
    el.after(['a', 'b']);
    el.replaceChildren(always(), ...list, cond ? 'a' : 'b');
    params.append('k', x ? 'a' : null);
    el.append(h('p', null, x ? h('i') : null));
    """
    js = tmp_path / "js"
    js.mkdir()
    (js / "ui.js").write_text("")
    (js / "t.js").write_text(src)
    monkeypatch.setattr(sys.modules[__name__], "JS", [js / "t.js"])
    monkeypatch.setattr(sys.modules[__name__], "STATIC", tmp_path)
    found = _offences()
    assert [f.split(" .")[0] for f in found] == ["js/t.js:4", "js/t.js:5", "js/t.js:6", "js/t.js:7"], found


# The three places the QA pass saw stray text, held to the helpers.

def _src(rel):
    return (STATIC / "js" / rel).read_text()


def test_fill_and_add_flatten_like_h():
    ui = _src("ui.js")
    for name in ("fill", "add"):
        m = re.search(rf"export function {name}\(el, \.\.\.kids\) \{{(.*?)\n\}}", ui, re.S)
        assert m and "appendKids(el, kids)" in m.group(1), name


def test_plate_page_requests_panel_cannot_print_null():
    # F1: requestsNode() is null for viewers and operators; it was handed to replaceChildren.
    src = _src("views/plate.js")
    body = src[src.index("function requestsNode(s) {"):]
    assert "return null;" in body[:body.index("\n  }\n")]
    call = src[src.index("requestsNode(s));") - 300:src.index("requestsNode(s));")]
    assert "fill(view," in call and "view.replaceChildren(" not in call


def test_alert_banner_cannot_print_null():
    # F2: a test alert or one without a crop gave the banner "null"/"nullnull".
    src = _src("app.js")
    assert "fill(bannerEl," in src
    assert not re.search(r"bannerEl\.replaceChildren\(\s*[^)\s]", src)


def test_watchlist_empty_list_note_cannot_print_null_or_commas():
    # F3: an array child became ", http://host/settings," and a viewer saw "null".
    src = _src("views/watchlist.js")
    assert "add(unlistedNote, 'Your plate list is empty" in src
    assert "unlistedNote.append(" not in src


def test_browser_notifications_are_each_browsers_choice():
    # F4: the server setting only allows them; any role turns them on for its own browser.
    app = _src("app.js")
    m = re.search(r"function notifyBrowser\(a\) \{\n(.*?)\n", app)
    assert m and "settings.notify_browser" in m.group(1) and "notifyHere()" in m.group(1)
    assert "localStorage" in app[app.index("export function notifyHere"):app.index("function notifyBrowser")]
    settings = _src("views/settings.js")
    assert "name: 'notify_here'" in settings and "'data-local': ''" in settings
    assert "Notification.requestPermission()" in settings
    # the viewer's read-only lock leaves the browser's own switch alone
    assert ":is(input, select, textarea):not([data-local])" in settings


def test_plate_page_asks_for_its_own_alerts():
    # F5: the newest 500 alerts of every plate left an old open alert without its answers.
    src = _src("views/plate.js")
    assert "get('/api/alerts', { plate: key, limit: 500 }" in src
    assert "if (a.plate !== key) continue;" in src  # an older server ignores `plate`


def test_bulk_dismiss_asks_and_sends_only_the_ids_shown():
    # F6: "Dismiss all" asks first and dismisses only the alerts the person saw.
    ui = _src("ui.js")
    body = ui[ui.index("export function confirmDismissAll(ids)"):]
    body = body[:body.index("\n}\n")]
    assert "dialog({" in body and "{ outcome: 'dismissed', ids }" in body
    assert "{ outcome }" not in ui  # the no-ids bulk form is gone
    for rel in ("views/overview.js", "views/watchlist.js"):
        src = _src(rel)
        assert "confirmDismissAll(ids)" in src, rel
        assert "ackAlert(null" not in src and "ackAlert(id === undefined" not in src, rel
    ov = _src("views/overview.js")
    # the toast counts what the server dismissed; the heading counts what the server holds
    assert "Number(r.acked)" in ov
    assert "Math.max(state.openAlerts, list.length)" in ov


def test_overview_alert_reloads_never_go_back_in_time():
    # F7: each alert on the stream reloads the list; an older answer must not replace a newer.
    src = _src("views/overview.js")
    body = src[src.index("async function loadAlerts()"):]
    body = body[:body.index("\n  }\n")]
    assert "fresh('alerts')" in body and "mine !== alertsToken" in body
    assert "alerts: null" in src


def test_audit_until_is_the_next_local_midnight():
    # F8: dayStart + 86400 is an hour off on the days the clocks change.
    src = _src("views/audit.js")
    assert "+ 86400" not in src
    assert "Number(m[3]) + 1)" in src and "const until = dayEnd(state.to);" in src


def test_plates_empty_state_offers_only_what_the_role_can_do():
    # F9: a viewer was offered Scan and Add camera.
    src = _src("views/plates.js")
    assert "canOperate() ? { label: 'Scan a photo'" in src
    assert "isAdmin() ? { label: 'Add camera'" in src


def test_compliance_text_limits_match_the_server():
    # F11: the website field allowed 300 characters; the server takes 200.
    services = (STATIC.parent / "services.py").read_text()
    limits = dict(re.findall(r'"(operator_\w+|sharing_statement)": \("[^"]+", (\d+)\)', services))
    assert limits, "TEXT_KEYS not found"
    src = _src("views/settings-compliance.js")
    for key, n in limits.items():
        m = re.search(rf"key: '{key}',[^}}]*?max: (\d+)", src)
        assert m and m.group(1) == n, (key, m and m.group(1), n)


def test_plates_paging_adds_history_entries():
    # F14: Back skipped every page of results.
    app = _src("app.js")
    assert re.search(r"export function pushQuery\(query\) \{[^}]*history\.pushState", app)
    src = _src("views/plates.js")
    body = src[src.index("function setPage(page)"):]
    assert "writeUrl({ push: state.page !== was })" in body[:body.index("\n  }\n")]


def test_alert_is_queued_before_its_camera_name_loads():
    # F10: an answer from another tab while the camera name loaded was missed.
    src = _src("app.js")
    body = src[src.index("bus.on('alert', async data => {"):]
    body = body[:body.index("\n});\n")]
    assert body.index("alertQueue = [data, ...alertQueue]") < body.index("await cameraNameFor(")


def test_exports_check_the_session_then_download_from_a_link_not_into_memory():
    # F12: "Downloading…" showed over a refused (401/403) download. X1: fetching the whole
    # export as a blob first could exhaust the tab's memory on a huge export; a preflight of
    # /api/me catches an ended session, then an ordinary link downloads it.
    ui = _src("ui.js")
    body = ui[ui.index("export function exportWithReason("):]
    body = body[:body.index("\n}\n")]
    assert "await get('/api/me')" in body
    assert "await download(" not in body and "createObjectURL" not in body and "blob" not in body
    assert body.index("await get('/api/me')") < body.index("a.click()") < body.index("toast(")
    assert "href: u.pathname + u.search" in body
    assert "Downloading" not in body


def test_long_unbroken_text_wraps_in_dialogs_and_search():
    # F13: a long camera name or query widened the dialog past its edge.
    css = (STATIC / "app.css").read_text()
    assert re.search(r"\.dialog-head h2, \.dialog-body \{ overflow-wrap: anywhere; \}", css)
    assert re.search(r"\.search-status, \.search-results li \{ overflow-wrap: anywhere; \}", css)


def test_add_camera_tests_the_source_before_saving():
    # F15: the README says Add camera tests the connection first; it saved without.
    src = _src("views/cameras.js")
    body = src[src.index("const save = async () => {"):]
    body = body[:body.index("\n    };\n")]
    assert body.index("await probe()") < body.index("send('POST', '/api/cameras'")
    assert "'Add anyway'" in body and "'Save anyway'" in body


def test_correcting_a_read_refuses_letters_outside_a_to_z():
    # F16: "ÄÖÜ123" was saved as "123".
    ui = _src("ui.js")
    body = ui[ui.index("export function plateProblem(text)"):]
    body = body[:body.index("\n}\n")]
    assert "normalize('NFKC')" in body and "Use only letters A–Z and digits" in body
    assert re.search(r"/\[\^A-Za-z0-9\\s\.\\-\]/\.test\(s\)", body)
    for rel in ("views/plate.js", "views/scan.js"):
        src = _src(rel)
        body = src[src.index("label: 'Save', kind: 'primary', icon: 'check'"):]
        body = body[:body.index("send('PATCH'")]
        assert "plateProblem(" in body, rel
