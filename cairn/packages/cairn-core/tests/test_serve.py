"""The upload page, over real HTTP on this computer."""

# ruff: noqa: S310  (these requests go to this computer only)

from __future__ import annotations

import re
import threading
from collections.abc import Iterator
from pathlib import Path
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import Request, urlopen

import pytest

from cairn_core.serve import CairnServer

EXAMPLE = Path(__file__).parents[3] / "examples" / "datasets" / "01_clean_sme"


@pytest.fixture
def server(tmp_path: Path) -> Iterator[CairnServer]:
    running = CairnServer(0, tmp_path)
    thread = threading.Thread(target=running.serve_forever, daemon=True)
    thread.start()
    yield running
    running.shutdown()
    running.server_close()


def _url(server: CairnServer, path: str) -> str:
    return f"http://127.0.0.1:{server.server_address[1]}{path}"


def _upload(server: CairnServer, token: str, reviewer: str = "") -> str:
    fields = {
        "token": token,
        "company": 'Larkspur "Components" <Ltd>',
        "currency": "gbp",
        "first": "2026-04",
        "reporting": "2026-09",
        "amount": "2500",
        "percent": "5",
        "preparer": "Sam Patel",
        "reviewer": reviewer,
    }
    body = b""
    for name, value in fields.items():
        body += (
            f'--B\r\nContent-Disposition: form-data; name="{name}"\r\n\r\n{value}\r\n'
        ).encode()
    for name, file in (("actuals", "trial_balance.csv"), ("budget", "budget.csv")):
        head = f'--B\r\nContent-Disposition: form-data; name="{name}"; filename="{file}"\r\n\r\n'
        body += head.encode() + (EXAMPLE / file).read_bytes() + b"\r\n"
    request = Request(
        _url(server, "/upload"),
        data=body + b"--B--\r\n",
        headers={"Content-Type": "multipart/form-data; boundary=B"},
    )
    with urlopen(request) as response:
        return str(response.read().decode())


def test_two_files_and_one_confirmation_give_a_pack(server: CairnServer) -> None:
    review = _upload(server, server.token)
    assert "Check where each account goes" in review
    run = re.search(r'name="run" value="(\w+)"', review)
    assert run is not None
    chosen = dict(
        re.findall(
            r'<select name="(line\d+)" required>(?:(?!</select>).)*?value="([^"]+)" selected',
            review,
        )
    )
    # The two accounts with no guess are the ones the person has to choose.
    empty = [name for name in re.findall(r'<select name="(line\d+)"', review) if name not in chosen]
    assert len(empty) == 2
    codes = re.findall(r'<tr class="check"><td>(\w+)</td>.*?<select name="(line\d+)"', review)
    truth = {"0031": "BS.NCA.ACC_DEPRECIATION", "2300": "BS.NCL.BORROWINGS"}
    chosen.update({name: truth[code] for code, name in codes if code in truth})
    form = urlencode({"token": server.token, "run": run[1], **chosen}).encode()
    with urlopen(Request(_url(server, "/confirm"), data=form)) as response:
        page = response.read().decode()

    assert "The pack is ready." in page
    with urlopen(_url(server, f"/out/{run[1]}/pack.html")) as response:
        pack = response.read().decode()
    assert "Self-reviewed" in pack
    assert "<Ltd>" not in pack
    with urlopen(_url(server, f"/out/{run[1]}/pack.pdf")) as response:
        assert response.read().startswith(b"%PDF")


def test_the_sample_button_gives_a_pack(server: CairnServer) -> None:
    form = urlencode({"token": server.token}).encode()
    with urlopen(Request(_url(server, "/sample"), data=form)) as response:
        assert "The pack is ready." in response.read().decode()


def test_a_form_from_elsewhere_is_refused(server: CairnServer) -> None:
    with pytest.raises(HTTPError) as refused:
        _upload(server, "guess")
    assert refused.value.code == 400


def test_another_host_name_is_refused(server: CairnServer) -> None:
    with pytest.raises(HTTPError) as refused:
        urlopen(Request(_url(server, "/"), headers={"Host": "evil.example:80"}))
    assert refused.value.code == 403
