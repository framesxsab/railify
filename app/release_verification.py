"""Live release verification for a deployed Railify service."""

from __future__ import annotations

import json
from collections.abc import Callable
from dataclasses import asdict, dataclass
from datetime import UTC, datetime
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


Fetcher = Callable[[str], ProbeResponse]


def fetch_url(url: str) -> ProbeResponse:
    request = Request(url, headers={"User-Agent": "Railify-Release-Verifier/0.1"})
    with urlopen(request, timeout=15) as response:  # noqa: S310 - URL is operator input.
        return ProbeResponse(
            status=response.status,
            headers={key.lower(): value for key, value in response.headers.items()},
            body=response.read(),
        )


def json_body(response: ProbeResponse, path: str) -> dict[str, object]:
    try:
        body = json.loads(response.body)
    except (UnicodeDecodeError, json.JSONDecodeError) as error:
        raise ReleaseVerificationError(f"{path} did not return JSON") from error
    if not isinstance(body, dict):
        raise ReleaseVerificationError(f"{path} returned a non-object JSON body")
    return body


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
        verified_security_headers=sorted(verified_headers),
    )
