"""Live release verification for a deployed Railify service."""

from __future__ import annotations

import json
from collections.abc import Callable, Mapping
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
from urllib.error import HTTPError
from urllib.parse import urljoin, urlparse
from urllib.request import Request, urlopen


class ReleaseVerificationError(RuntimeError):
    pass


@dataclass(frozen=True)
class ProbeResponse:
    status: int
    headers: dict[str, str]
    body: bytes


@dataclass(frozen=True)
class ReleaseEvidence:
    checked_at: str
    base_url: str
    deployment_mode: str
    dataset_id: str
    graph_checksum: str
    coverage_label: str
    statuses: dict[str, int]
    verified_security_headers: list[str]

    def as_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


@dataclass(frozen=True)
class OperationalSmokeEvidence:
    checked_at: str
    base_url: str
    deployment_mode: str
    backend_mode: str
    data_provenance: str
    sweeper_state: str
    statuses: dict[str, int]
    verified_security_headers: list[str]
    pmtiles_content_range: str
    metrics_blocked: bool | None = None

    def as_json(self) -> str:
        return json.dumps(asdict(self), sort_keys=True)


Fetcher = Callable[[str], ProbeResponse]
HeaderFetcher = Callable[[str, Mapping[str, str] | None], ProbeResponse]


def fetch_url(url: str, headers: Mapping[str, str] | None = None) -> ProbeResponse:
    req_headers = {"User-Agent": "Railify-Release-Verifier/1.0"}
    if headers:
        req_headers.update(headers)
    request = Request(url, headers=req_headers)
    try:
        with urlopen(request, timeout=15) as response:  # noqa: S310 - URL is operator input.
            return ProbeResponse(
                status=response.status,
                headers={key.lower(): value for key, value in response.headers.items()},
                body=response.read(),
            )
    except HTTPError as err:
        return ProbeResponse(
            status=err.code,
            headers={key.lower(): value for key, value in err.headers.items()},
            body=err.read(),
        )


def json_body(response: ProbeResponse, path: str) -> dict[str, object]:
    try:
        body = json.loads(response.body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ReleaseVerificationError(f"{path} did not return JSON") from error
    if not isinstance(body, dict):
        raise ReleaseVerificationError(f"{path} returned a non-object JSON body")
    return body


def _verify_security_headers(
    responses: Mapping[str, ProbeResponse],
    *,
    allow_local: bool,
) -> list[str]:
    required_headers = {
        "content-security-policy",
        "permissions-policy",
        "referrer-policy",
        "x-content-type-options",
        "x-frame-options",
    }
    if not allow_local:
        required_headers.add("strict-transport-security")
    verified_headers: set[str] = set()
    for path, response in responses.items():
        missing = required_headers - response.headers.keys()
        if missing:
            raise ReleaseVerificationError(
                f"{path} missing security headers: {', '.join(sorted(missing))}"
            )
        verified_headers.update(required_headers)
    return sorted(verified_headers)


def verify_deployment(
    base_url: str,
    *,
    expected_dataset_id: str,
    expected_graph_checksum: str,
    allow_local: bool = False,
    fetcher: Fetcher = fetch_url,
) -> ReleaseEvidence:
    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ReleaseVerificationError("base URL must be an absolute HTTP(S) URL")
    if not allow_local and parsed.scheme != "https":
        raise ReleaseVerificationError("production verification requires HTTPS")
    normalized_base = base_url.rstrip("/") + "/"
    paths = ("/api/health", "/api/ready", "/api/graph", "/")
    responses = {
        path: fetcher(urljoin(normalized_base, path.lstrip("/"))) for path in paths
    }
    failed = {
        path: response.status
        for path, response in responses.items()
        if response.status != 200
    }
    if failed:
        raise ReleaseVerificationError(f"release endpoints failed: {failed}")

    health = json_body(responses["/api/health"], "/api/health")
    readiness = json_body(responses["/api/ready"], "/api/ready")
    graph = json_body(responses["/api/graph"], "/api/graph")
    if health.get("status") != "ok" or health.get("service") != "railify":
        raise ReleaseVerificationError(
            "health response does not identify a healthy Railify service"
        )
    expected_mode = "local" if allow_local else "production"
    if readiness.get("deployment_mode") != expected_mode:
        raise ReleaseVerificationError(
            f"expected deployment mode {expected_mode}, got {readiness.get('deployment_mode')}"
        )
    if readiness.get("synthetic_inputs") is not allow_local:
        raise ReleaseVerificationError("synthetic input state does not match verification mode")
    if readiness.get("dataset_id") != expected_dataset_id:
        raise ReleaseVerificationError("readiness dataset ID does not match release expectation")
    if readiness.get("graph_checksum") != expected_graph_checksum:
        raise ReleaseVerificationError(
            "readiness graph checksum does not match release expectation"
        )
    if graph.get("graph_checksum") != expected_graph_checksum:
        raise ReleaseVerificationError("graph metadata checksum does not match release expectation")

    verified = _verify_security_headers(responses, allow_local=allow_local)
    if "frame-ancestors 'none'" not in responses["/"].headers["content-security-policy"]:
        raise ReleaseVerificationError("homepage CSP must deny framing")
    if responses["/"].headers["x-frame-options"].upper() != "DENY":
        raise ReleaseVerificationError("homepage X-Frame-Options must be DENY")
    if responses["/"].headers["x-content-type-options"].lower() != "nosniff":
        raise ReleaseVerificationError("homepage X-Content-Type-Options must be nosniff")

    return ReleaseEvidence(
        checked_at=datetime.now(UTC).isoformat(),
        base_url=normalized_base.rstrip("/"),
        deployment_mode=expected_mode,
        dataset_id=expected_dataset_id,
        graph_checksum=expected_graph_checksum,
        coverage_label=str(readiness.get("coverage_label", "")),
        statuses={path: response.status for path, response in responses.items()},
        verified_security_headers=verified,
    )


def verify_operational_smoke(
    base_url: str,
    *,
    allow_local: bool = False,
    expected_provenance: str | None = "real_timetable",
    require_pmtiles: bool = False,
    verify_metrics_blocked: bool = False,
    metrics_headers: Mapping[str, str] | None = None,
    fetcher: HeaderFetcher = fetch_url,
) -> OperationalSmokeEvidence:
    """Run automated post-deploy Track B smoke probe against any target Railify URL."""

    parsed = urlparse(base_url)
    if parsed.scheme not in {"http", "https"} or not parsed.netloc:
        raise ReleaseVerificationError("base URL must be an absolute HTTP(S) URL")
    if not allow_local and parsed.scheme != "https":
        raise ReleaseVerificationError("production verification requires HTTPS")
    normalized_base = base_url.rstrip("/") + "/"

    targets: list[tuple[str, Mapping[str, str] | None]] = [
        ("/healthz", None),
        ("/readyz", None),
        ("/api/radar/active?bbox=68,6,97,36&zoom=5", None),
        ("/api/trains/nearby?lat=26.4539&lon=80.3512&radius_km=5", None),
        ("/api/tiles/india-rail.pmtiles", {"Range": "bytes=0-4095"}),
        ("/api/terrain/config", None),
    ]
    responses: dict[str, ProbeResponse] = {}
    for path, req_headers in targets:
        responses[path] = fetcher(urljoin(normalized_base, path.lstrip("/")), req_headers)

    for path in (
        "/healthz",
        "/readyz",
        "/api/radar/active?bbox=68,6,97,36&zoom=5",
        "/api/trains/nearby?lat=26.4539&lon=80.3512&radius_km=5",
        "/api/terrain/config",
    ):
        if responses[path].status != 200:
            raise ReleaseVerificationError(
                f"{path} returned unexpected status {responses[path].status}"
            )

    healthz = json_body(responses["/healthz"], "/healthz")
    if healthz.get("status") != "ok" or healthz.get("service") != "railify":
        raise ReleaseVerificationError("/healthz did not return healthy Railify status")

    readyz = json_body(responses["/readyz"], "/readyz")
    if readyz.get("status") != "ready":
        raise ReleaseVerificationError("/readyz did not return status=ready")
    provenance = str(readyz.get("data_provenance", ""))
    if expected_provenance is not None and provenance != expected_provenance:
        raise ReleaseVerificationError(
            f"expected /readyz data_provenance == {expected_provenance!r}, got {provenance!r}"
        )

    radar = json_body(
        responses["/api/radar/active?bbox=68,6,97,36&zoom=5"],
        "/api/radar/active",
    )
    if not isinstance(radar.get("trains"), list):
        raise ReleaseVerificationError("/api/radar/active missing trains list")

    nearby = json_body(
        responses["/api/trains/nearby?lat=26.4539&lon=80.3512&radius_km=5"],
        "/api/trains/nearby",
    )
    if not isinstance(nearby.get("approaching"), list) or not isinstance(
        nearby.get("just_passed"), list
    ):
        raise ReleaseVerificationError("/api/trains/nearby missing approaching/just_passed lists")

    pmtiles = responses["/api/tiles/india-rail.pmtiles"]
    if pmtiles.status == 404 and not require_pmtiles:
        content_range = "skipped_absent"
    elif pmtiles.status != 206:
        raise ReleaseVerificationError(
            f"/api/tiles/india-rail.pmtiles Range probe returned {pmtiles.status}, expected 206"
        )
    else:
        content_range = pmtiles.headers.get("content-range", "")
        if not content_range.startswith("bytes 0-"):
            raise ReleaseVerificationError(
                f"/api/tiles/india-rail.pmtiles missing valid Content-Range: {content_range!r}"
            )
        if "gzip" in pmtiles.headers.get("content-encoding", "").lower():
            raise ReleaseVerificationError(
                "/api/tiles/india-rail.pmtiles byte-range response must not be proxy-gzipped"
            )

    terrain_cfg = json_body(responses["/api/terrain/config"], "/api/terrain/config")
    if terrain_cfg.get("encoding") != "terrarium":
        raise ReleaseVerificationError("/api/terrain/config missing terrarium encoding")

    verified_headers = _verify_security_headers(responses, allow_local=allow_local)

    metrics_blocked: bool | None = None
    if verify_metrics_blocked:
        metrics_resp = fetcher(urljoin(normalized_base, "api/metrics"), metrics_headers)
        responses["/api/metrics"] = metrics_resp
        if metrics_resp.status not in {403, 404}:
            raise ReleaseVerificationError(
                "/api/metrics must be blocked externally "
                f"(expected 403/404, got {metrics_resp.status})"
            )
        metrics_blocked = True

    return OperationalSmokeEvidence(
        checked_at=datetime.now(UTC).isoformat(),
        base_url=normalized_base.rstrip("/"),
        deployment_mode="local" if allow_local else "production",
        backend_mode=str(readyz.get("backend_mode", "")),
        data_provenance=provenance,
        sweeper_state=str(readyz.get("sweeper_state", "disabled")),
        statuses={path: resp.status for path, resp in responses.items()},
        verified_security_headers=verified_headers,
        pmtiles_content_range=content_range,
        metrics_blocked=metrics_blocked,
    )
