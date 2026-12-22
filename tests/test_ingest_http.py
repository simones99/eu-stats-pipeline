"""Live ingestion against a fake HTTP layer: retries and lineage, without network access."""

from pathlib import Path

import pytest
import requests

from eustats.ingest import ingest

ROOT = Path(__file__).resolve().parents[1]
CONFIG = ROOT / "config" / "datasets.yml"

CODELIST_XML = (
    '<m:Structure xmlns:m="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/message"'
    ' xmlns:s="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/structure"'
    ' xmlns:c="http://www.sdmx.org/resources/sdmxml/schemas/v2_1/common">'
    '<s:Code id="EL"><c:Name xml:lang="en">Greece</c:Name></s:Code></m:Structure>'
)


class FakeEurostat:
    """Answers every URL; `failures` are served first to URLs containing `failing`."""

    def __init__(self, failing: str = "", failures: tuple = ()):
        self.failing = failing
        self.failures = list(failures)
        self.requested: list[str] = []

    def get(self, url, timeout=None):
        self.requested.append(url)
        if self.failing and self.failing in url and self.failures:
            failure = self.failures.pop(0)
            if isinstance(failure, Exception):
                raise failure
            return self._response(url, failure, b"")
        body = CODELIST_XML.encode() if "/codelist/" in url else b"geo,OBS_VALUE\nIT,1\nNL,2\n"
        return self._response(url, 200, body)

    def attempts(self, fragment: str) -> int:
        return sum(fragment in url for url in self.requested)

    @staticmethod
    def _response(url, status, body):
        response = requests.Response()
        response.status_code = status
        response.url = url
        response._content = body
        response.encoding = "utf-8"
        return response


@pytest.fixture
def waits(monkeypatch):
    """Record the pauses between attempts instead of sleeping."""
    recorded: list[float] = []
    monkeypatch.setattr("time.sleep", recorded.append)
    return recorded


def serve(monkeypatch, server: FakeEurostat) -> FakeEurostat:
    monkeypatch.setattr(requests, "get", server.get)
    return server


@pytest.mark.parametrize(
    "failure",
    [429, 500, 503, requests.Timeout("too slow"), requests.ConnectionError("reset by peer")],
    ids=["429", "500", "503", "timeout", "connection"],
)
@pytest.mark.parametrize("source", ["demo_r_d2jan", "codelist/ESTAT/GEO", "gisco-services"])
def test_transient_failures_are_retried_for_every_kind_of_download(
    tmp_path, monkeypatch, waits, source, failure
):
    server = serve(monkeypatch, FakeEurostat(source, (failure, failure)))

    ingest(tmp_path, CONFIG)

    assert server.attempts(source) == 3


def test_a_client_error_is_not_retried(tmp_path, monkeypatch, waits):
    server = serve(monkeypatch, FakeEurostat("demo_r_d2jan", (404,)))

    with pytest.raises(requests.HTTPError, match="404"):
        ingest(tmp_path, CONFIG)

    assert server.attempts("demo_r_d2jan") == 1
    assert waits == []


def test_retries_are_bounded_and_wait_longer_each_time(tmp_path, monkeypatch, waits):
    server = serve(monkeypatch, FakeEurostat("demo_r_d2jan", (503,) * 20))

    with pytest.raises(requests.HTTPError, match="503"):
        ingest(tmp_path, CONFIG)

    assert server.attempts("demo_r_d2jan") == 4
    assert waits == [2, 4, 8]


def test_the_emissions_bridge_is_downloaded_whole_and_recorded_in_the_manifest(
    tmp_path, monkeypatch, waits
):
    serve(monkeypatch, FakeEurostat())

    manifest = ingest(tmp_path, CONFIG)

    entry = next(e for e in manifest["files"] if e["file"] == "emissions_bridge.csv")
    # All bridge items and geographies, greenhouse gases in thousand tonnes, from 1995.
    assert entry["source_url"] == (
        "https://ec.europa.eu/eurostat/api/dissemination/sdmx/2.1/data/"
        "env_ac_aibrid_r2/A.GHG..THS_T.?format=SDMX-CSV&startPeriod=1995"
    )
    assert entry["dataset_code"] == "env_ac_aibrid_r2"
    # sha256 of the served bytes, from `printf 'geo,OBS_VALUE\nIT,1\nNL,2\n' | shasum -a 256`
    assert entry["sha256"] == "08f6e78de64e458c4c1e37931c7f4a02211f93d59b1eb3f1b110665d62e39f33"
    assert entry["rows"] == 2
    assert entry["offline_fixture"] is False
