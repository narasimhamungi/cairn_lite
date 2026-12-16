"""``cairn serve``: a page on this computer that takes a trial balance and a budget and gives
back the pack. There is no sign-in: it listens on 127.0.0.1 only, for the person running it.

It adds no logic of its own. It writes a dataset folder, which ``cairn run`` could also run,
and shows what the pipeline made of it. Folders are deleted when the server stops.
"""

from __future__ import annotations

import json
import secrets
import tempfile
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import date
from email.parser import BytesParser
from email.policy import default as email_policy
from html import escape
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from shutil import copytree
from typing import Final
from urllib.parse import parse_qs

from cairn_core.analysis.config import ConfigError
from cairn_core.analysis.manifest import run_and_record
from cairn_core.analysis.pipeline import RunResult, run_folder, standard_chart
from cairn_core.analysis.review import ReviewError
from cairn_core.mapping.suggest import MappingError

MAX_UPLOAD: Final = 20 * 1024 * 1024
_SAMPLE: Final = Path(__file__).parents[4] / "examples" / "datasets" / "04_big_variances"
_DOWNLOADS: Final = {
    "pack.html": "text/html; charset=utf-8",
    "pack.pdf": "application/pdf",
    "pack.xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
    "mapping.csv": "text/csv; charset=utf-8",
}
_STYLE: Final = """
body{font:15px/1.5 system-ui,sans-serif;max-width:60rem;margin:2rem auto;padding:0 1rem}
label{display:block;margin:.6rem 0}input,select,button{font:inherit;padding:.25rem}
table{border-collapse:collapse;width:100%}td,th{border-bottom:1px solid #ddd;padding:.3rem;
text-align:left}tr.check{background:#fff4d6}.error{color:#a00}
"""


@dataclass(frozen=True, slots=True)
class Upload:
    filename: str
    content: bytes


class UploadError(ValueError):
    """Something in the form cannot be used."""


def _page(title: str, body: str) -> bytes:
    return (
        f"<!doctype html><meta charset=utf-8><title>{escape(title)}</title>"
        f"<style>{_STYLE}</style><h1>{escape(title)}</h1>{body}"
    ).encode()


def _start(token: str, error: str = "") -> bytes:
    note = f'<p class="error">{escape(error)}</p>' if error else ""
    today = date.today()
    month = f"{today.year}-{today.month:02d}"
    sample = (
        f'<form method="post" action="/sample"><input type="hidden" name="token" value="{token}">'
        "<p><button>Try it with sample files (made-up company)</button></p></form>"
        if _SAMPLE.is_dir()
        else ""
    )
    return _page(
        "Cairn: budget against actual",
        f"""{note}{sample}<form method="post" action="/upload" enctype="multipart/form-data">
<input type="hidden" name="token" value="{token}">
<label>Company <input name="company" required></label>
<label>Currency <input name="currency" value="GBP" size="4" required></label>
<label>First month of the year <input type="month" name="first" required></label>
<label>Month to report <input type="month" name="reporting" value="{month}" required></label>
<label>Trial balance (.csv or .xlsx: Period, Nominal Code, Account Name, Debit, Credit; monthly
movements) <input type="file" name="actuals" accept=".csv,.xlsx" required></label>
<label>Budget (Period, Nominal Code, Account Name, Amount; revenue negative, costs positive)
<input type="file" name="budget" accept=".csv,.xlsx" required></label>
<label><input type="checkbox" name="movements"> These figures really are monthly movements, even
if they grow every month</label>
<label>A line is material when it differs by at least
<input name="amount" value="2500" size="8"> and <input name="percent" value="5" size="4">%</label>
<label>Prepared by <input name="preparer" required></label>
<label>Reviewed by (leave empty if nobody else did; the pack will say so)
<input name="reviewer"></label>
<p><button>Read the files</button></p></form>""",
    )


def _quoted(value: str) -> str:
    """``value`` as a TOML string."""
    return json.dumps(value, ensure_ascii=False).replace("\x7f", "\\u007f")


def write_dataset(folder: Path, fields: Mapping[str, str], files: Mapping[str, Upload]) -> None:
    """The dataset folder for one filled-in form."""

    def need(name: str) -> str:
        value = fields.get(name, "").strip()
        if not value:
            raise UploadError(f"Fill in {name}.")
        return value

    names = {}
    for key, stem in (("actuals", "trial_balance"), ("budget", "budget")):
        upload = files.get(key)
        if upload is None or not upload.content:
            raise UploadError(f"Choose the {stem.replace('_', ' ')} file.")
        suffix = Path(upload.filename).suffix.lower()
        if suffix not in {".csv", ".xlsx"}:
            raise UploadError("Files must be .csv or .xlsx.")
        names[key] = stem + suffix
        (folder / names[key]).write_bytes(upload.content)
    preparer = need("preparer")
    reviewer = fields.get("reviewer", "").strip()
    alone = (
        not reviewer
        or " ".join(reviewer.split()).casefold() == " ".join(preparer.split()).casefold()
    )
    rules = ["SOD-02", "SOD-03"] if alone else []
    movements = "movements = true\n" if fields.get("movements") else ""
    waivers = "".join(
        f'\n[[waiver]]\nrule = "{rule}"\nreason = "Run by one person on their own computer"\n'
        f'recorded_by = {_quoted(preparer)}\nrecorded_on = "{date.today().isoformat()}"\n'
        for rule in rules
    )
    (folder / "decisions.csv").write_text("ledger,account_code,line_code\n", encoding="utf-8")
    (folder / "run.toml").write_text(
        f"""[company]
name = {_quoted(need("company"))}
currency = {_quoted(need("currency").upper())}

[periods]
first = {_quoted(need("first"))}
reporting = {_quoted(need("reporting"))}

[materiality]
variance_amount = {_quoted(need("amount"))}
variance_percent = {_quoted(need("percent"))}
mapping_amount = "25000"

[review]
decisions = "decisions.csv"
prepared_by = {_quoted(preparer)}
approved_by = {_quoted(preparer if alone else reviewer)}
self_reviewed = {json.dumps(rules)}
{waivers}
[[actuals]]
file = "{names["actuals"]}"
ledger = "main"
entity = "company"
{movements}
[budget]
file = "{names["budget"]}"
ledger = "main"
entity = "company"
""",
        encoding="utf-8",
    )


def _review(token: str, run: str, result: RunResult) -> bytes:
    chart = standard_chart()
    postable = [line for line in chart.lines if line.code in chart.postable_codes]
    rows = []
    # Accounts Cairn is unsure about come first.
    for index, item in sorted(
        enumerate(result.accounts), key=lambda pair: pair[1].source != "none"
    ):
        chosen = item.final_line or item.suggestion.line_code
        options = '<option value="">choose a line</option>' + "".join(
            f'<option value="{line.code}"{" selected" if line.code == chosen else ""}>'
            f"{escape(line.name)} ({line.code})</option>"
            for line in postable
        )
        unsure = item.source == "none"
        rows.append(
            f'<tr class="{"check" if unsure else ""}"><td>{escape(item.account_code)}</td>'
            f"<td>{escape(item.account_name)}</td>"
            f'<td><select name="line{index}" required>{options}</select></td>'
            f"<td>{'check this' if unsure else ''}</td></tr>"
        )
    count = sum(1 for item in result.accounts if item.source == "none")
    return _page(
        "Check where each account goes",
        f"""<p>{count} of {len(result.accounts)} accounts need your eye. They are highlighted,
with Cairn's guess selected where it has one.</p><form method="post" action="/confirm">
<input type="hidden" name="token" value="{token}"><input type="hidden" name="run" value="{run}">
<table><tr><th>Code</th><th>Account</th><th>Goes to</th><th></th></tr>{"".join(rows)}</table>
<label><input type="checkbox" required> I have checked the highlighted rows</label>
<p><button>Make the pack</button></p></form>""",
    )


def _decisions(folder: Path, result: RunResult, fields: Mapping[str, str]) -> None:
    lines = ["ledger,account_code,line_code"]
    codes = standard_chart().postable_codes
    for index, item in enumerate(result.accounts):
        line = fields.get(f"line{index}", "")
        if line in codes:
            account = item.account_code.replace('"', '""')
            lines.append(f'{item.ledger},"{account}",{line}')
    (folder / "decisions.csv").write_text("\n".join(lines) + "\n", encoding="utf-8")


def _report(run: str, out: Path, result: RunResult) -> bytes:
    links = " · ".join(
        f'<a href="/out/{run}/{name}">{name}</a>' for name in _DOWNLOADS if (out / name).is_file()
    )
    verdict = "The pack is ready." if result.approved else "Blocked: the pack lists why."
    return _page(
        verdict,
        f'<p>{links} · <a href="/">start again</a></p>'
        f'<iframe src="/out/{run}/pack.html" style="width:100%;height:75vh"></iframe>',
    )


class CairnServer(ThreadingHTTPServer):
    daemon_threads = True

    def __init__(self, port: int, work: Path) -> None:
        super().__init__(("127.0.0.1", port), _Handler)
        self.work = work
        # A form posted from another website cannot know this, so it is refused.
        self.token = secrets.token_urlsafe(24)


class _Handler(BaseHTTPRequestHandler):
    server: CairnServer

    def _send(
        self,
        body: bytes,
        status: HTTPStatus = HTTPStatus.OK,
        kind: str = "text/html; charset=utf-8",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", kind)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        self.wfile.write(body)

    def _local(self) -> bool:
        """Refuses other host names, which a website could point at 127.0.0.1."""
        port = self.server.server_address[1]
        return self.headers.get("Host", "") in {f"127.0.0.1:{port}", f"localhost:{port}"}

    def _folder(self, run: str) -> Path:
        if not run.isalnum() or not (self.server.work / run).is_dir():
            raise UploadError("That run is no longer here. Start again.")
        return self.server.work / run

    def do_GET(self) -> None:
        parts = self.path.strip("/").split("/")
        if not self._local():
            self._send(b"", HTTPStatus.FORBIDDEN)
        elif self.path == "/":
            self._send(_start(self.server.token))
        elif len(parts) == 3 and parts[0] == "out" and parts[2] in _DOWNLOADS:
            path = self.server.work / parts[1] / "out" / parts[2]
            if parts[1].isalnum() and path.is_file():
                self._send(path.read_bytes(), kind=_DOWNLOADS[parts[2]])
            else:
                self._send(b"", HTTPStatus.NOT_FOUND)
        else:
            self._send(b"", HTTPStatus.NOT_FOUND)

    def _form(self) -> tuple[dict[str, str], dict[str, Upload]]:
        length = int(self.headers.get("Content-Length") or 0)
        if not 0 <= length <= MAX_UPLOAD:
            raise UploadError("Those files are too large.")
        body = self.rfile.read(length)
        kind = self.headers.get("Content-Type", "")
        if not kind.startswith("multipart/form-data"):
            parsed = parse_qs(body.decode("utf-8", "replace"))
            return {key: values[0] for key, values in parsed.items()}, {}
        message = BytesParser(policy=email_policy).parsebytes(
            f"Content-Type: {kind}\r\n\r\n".encode() + body
        )
        fields: dict[str, str] = {}
        files: dict[str, Upload] = {}
        for part in message.iter_parts():
            name = str(part.get_param("name", header="content-disposition"))
            content = part.get_payload(decode=True)
            content = content if isinstance(content, bytes) else b""
            filename = part.get_filename()
            if filename is None:
                fields[name] = content.decode("utf-8", "replace")
            else:
                files[name] = Upload(filename, content)
        return fields, files

    def _handle_post(self) -> bytes:
        fields, files = self._form()
        if not secrets.compare_digest(fields.get("token", "").encode(), self.server.token.encode()):
            raise UploadError("This page is out of date. Try again.")
        if self.path == "/confirm":
            folder = self._folder(fields.get("run", ""))
            _decisions(folder / "data", run_folder(folder / "data"), fields)
            result, _ = run_and_record(folder / "data", folder / "out")
            return _report(folder.name, folder / "out", result)
        run = secrets.token_hex(12)
        data = self.server.work / run / "data"
        if self.path == "/sample" and _SAMPLE.is_dir():
            copytree(_SAMPLE, data)
        elif self.path == "/upload":
            data.mkdir(parents=True)
            write_dataset(data, fields, files)
        else:
            raise UploadError("No such page.")
        result = run_folder(data)
        if result.accounts and self.path == "/upload":
            return _review(self.server.token, run, result)
        out = data.parent / "out"
        result, _ = run_and_record(data, out)
        return _report(run, out, result)

    def do_POST(self) -> None:
        if not self._local():
            self._send(b"", HTTPStatus.FORBIDDEN)
            return
        try:
            self._send(self._handle_post())
        except (UploadError, ConfigError, ReviewError, MappingError) as error:
            self._send(_start(self.server.token, str(error)), HTTPStatus.BAD_REQUEST)


def serve(port: int) -> None:
    with tempfile.TemporaryDirectory(prefix="cairn-") as work:
        server = CairnServer(port, Path(work))
        print(f"Open http://127.0.0.1:{server.server_address[1]}  (Ctrl+C to stop)")
        try:
            server.serve_forever()
        except KeyboardInterrupt:
            pass
        finally:
            server.server_close()
