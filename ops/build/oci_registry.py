#!/usr/bin/env python3
"""Pure-Python OCI Distribution v2 registry client for byte-exact manifest copying and pruning.

Preserves exact manifest and multi-architecture OCI index / Docker manifest-list bytes so copied
tags resolve to the exact recorded `sha256:` digest without rebuilding or re-serializing JSON.
"""

from __future__ import annotations

import base64
from dataclasses import dataclass
import hashlib
import json
import os
from pathlib import Path
import re
import subprocess
import urllib.error
import urllib.parse
import urllib.request


DIGEST_RE = re.compile(r"^sha256:[0-9a-f]{64}$")
MANIFEST_ACCEPT = ", ".join([
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
    "application/vnd.oci.image.manifest.v1+json",
    "application/vnd.docker.distribution.manifest.v2+json",
])
INDEX_MEDIA_TYPES = frozenset({
    "application/vnd.oci.image.index.v1+json",
    "application/vnd.docker.distribution.manifest.list.v2+json",
})
COSIGN_ARTIFACT_SUFFIXES = (".sig", ".att", ".sbom")
LOOPBACK_HOSTS = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(frozen=True)
class ImageReference:
    registry: str
    repository: str
    tag: str | None = None
    digest: str | None = None

    @property
    def name(self) -> str:
        return f"{self.registry}/{self.repository}"

    @property
    def reference(self) -> str:
        if self.digest:
            return f"{self.name}@{self.digest}"
        if self.tag:
            return f"{self.name}:{self.tag}"
        return self.name

    @property
    def api_host(self) -> str:
        if self.registry in ("docker.io", "index.docker.io"):
            return "registry-1.docker.io"
        return self.registry

    @property
    def scheme(self) -> str:
        host = self.api_host.split(":", 1)[0].strip("[]")
        if host in LOOPBACK_HOSTS:
            return "http"
        return "https"


def parse_reference(reference: str) -> ImageReference:
    """Parse an OCI image reference into (registry, repository, tag, digest)."""
    digest = None
    tag = None
    body = reference.strip()
    if not body:
        raise ValueError("empty image reference")
    if "@" in body:
        body, digest = body.rsplit("@", 1)
        if not DIGEST_RE.fullmatch(digest):
            raise ValueError(f"invalid digest in reference {reference!r}")
    # Separate optional tag only if ':' occurs after the last '/'.
    last_slash = body.rfind("/")
    last_colon = body.rfind(":")
    if last_colon > last_slash:
        body, tag = body[:last_colon], body[last_colon + 1:]
        if not tag:
            raise ValueError(f"empty tag in reference {reference!r}")

    parts = body.split("/", 1)
    if len(parts) == 1:
        registry = "docker.io"
        repository = f"library/{parts[0]}"
    elif "." in parts[0] or ":" in parts[0] or parts[0] == "localhost":
        registry, repository = parts[0], parts[1]
    else:
        registry = "docker.io"
        repository = body

    if not repository:
        raise ValueError(f"missing repository in reference {reference!r}")
    return ImageReference(registry=registry, repository=repository, tag=tag, digest=digest)


def _docker_config_path(docker_config: Path | None = None) -> Path:
    if docker_config is not None:
        return docker_config / "config.json"
    env_dir = os.environ.get("DOCKER_CONFIG")
    if env_dir:
        return Path(env_dir) / "config.json"
    return Path.home() / ".docker" / "config.json"


def _credential_keys(registry: str) -> list[str]:
    if registry in ("docker.io", "index.docker.io", "registry-1.docker.io"):
        return [
            "https://index.docker.io/v1/",
            "index.docker.io",
            "registry-1.docker.io",
            "docker.io",
        ]
    return [registry, f"https://{registry}", f"http://{registry}"]


def load_registry_credentials(
    registry: str,
    *,
    docker_config: Path | None = None,
    anonymous: bool = False,
) -> tuple[str, str] | None:
    """Resolve (username, password) from env or Docker config, or None for anonymous access."""
    if anonymous:
        return None
    if registry in ("docker.io", "index.docker.io", "registry-1.docker.io"):
        user = os.environ.get("DOCKERHUB_USERNAME")
        pwd = os.environ.get("DOCKERHUB_TOKEN") or os.environ.get("DOCKERHUB_PASSWORD")
        if user and pwd:
            return user, pwd
    elif registry == os.environ.get("CEDAR_DOCKER_REGISTRY_HOST", "nexus.bmir.stanford.edu"):
        user = os.environ.get("BMIR_NEXUS_USERNAME")
        pwd = os.environ.get("BMIR_NEXUS_PASSWORD")
        if user and pwd:
            return user, pwd

    cfg_path = _docker_config_path(docker_config)
    if not cfg_path.is_file():
        return None
    try:
        cfg = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return None

    auths = cfg.get("auths") or {}
    keys = _credential_keys(registry)
    for key in keys:
        entry = auths.get(key)
        if isinstance(entry, dict) and entry.get("auth"):
            decoded = base64.b64decode(entry["auth"]).decode("utf-8")
            if ":" in decoded:
                u, p = decoded.split(":", 1)
                return u, p

    cred_helpers = cfg.get("credHelpers") or {}
    helper = None
    for key in keys:
        if key in cred_helpers:
            helper = cred_helpers[key]
            break
    if not helper:
        helper = cfg.get("credsStore")
    if helper:
        for key in keys:
            try:
                proc = subprocess.run(
                    [f"docker-credential-{helper}", "get"],
                    input=key,
                    text=True,
                    capture_output=True,
                    check=False,
                    timeout=10,
                )
            except (OSError, subprocess.SubprocessError):
                break
            if proc.returncode == 0 and proc.stdout.strip():
                try:
                    data = json.loads(proc.stdout)
                except json.JSONDecodeError:
                    continue
                if data.get("Username") and data.get("Secret"):
                    return data["Username"], data["Secret"]
    return None


def _parse_www_authenticate(header: str) -> tuple[str, dict[str, str]]:
    header = header.strip()
    if " " not in header:
        return header.lower(), {}
    scheme, rest = header.split(" ", 1)
    params = dict(re.findall(r'([a-zA-Z0-9_-]+)="([^"]*)"', rest))
    return scheme.lower(), params


class OciRegistryClient:
    """Minimal OCI Distribution v2 client supporting anonymous, Basic, and Bearer token auth."""

    def __init__(
        self,
        *,
        docker_config: Path | None = None,
        anonymous: bool = False,
        timeout: float = 120.0,
    ) -> None:
        self.docker_config = docker_config
        self.anonymous = anonymous
        self.timeout = timeout
        self._bearer_tokens: dict[tuple[str, str, str], str] = {}

    def _basic_header(self, registry: str) -> str | None:
        creds = load_registry_credentials(
            registry, docker_config=self.docker_config, anonymous=self.anonymous,
        )
        if not creds:
            return None
        token = base64.b64encode(f"{creds[0]}:{creds[1]}".encode("utf-8")).decode("ascii")
        return f"Basic {token}"

    def _fetch_bearer_token(self, registry: str, params: dict[str, str]) -> str:
        realm = params.get("realm")
        if not realm:
            raise RuntimeError(f"Registry {registry} Bearer challenge missing realm")
        service = params.get("service", "")
        scope = params.get("scope", "")
        cache_key = (realm, service, scope)
        if cache_key in self._bearer_tokens:
            return self._bearer_tokens[cache_key]
        query: dict[str, str] = {}
        if service:
            query["service"] = service
        if scope:
            query["scope"] = scope
        url = realm
        if query:
            sep = "&" if "?" in realm else "?"
            url = f"{realm}{sep}{urllib.parse.urlencode(query)}"
        headers: dict[str, str] = {}
        basic = self._basic_header(registry)
        if basic:
            headers["Authorization"] = basic
        req = urllib.request.Request(url, headers=headers, method="GET")
        with urllib.request.urlopen(req, timeout=self.timeout) as resp:
            payload = json.loads(resp.read().decode("utf-8"))
        token = payload.get("token") or payload.get("access_token")
        if not token:
            raise RuntimeError(f"Token service {realm} returned no token")
        self._bearer_tokens[cache_key] = token
        return token

    def _request(
        self,
        registry: str,
        method: str,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        data: bytes | None = None,
        allow_404: bool = False,
    ) -> tuple[int, dict[str, str], bytes]:
        req_headers = dict(headers or {})
        attempt_auth = True
        while True:
            req = urllib.request.Request(url, data=data, headers=req_headers, method=method)
            try:
                with urllib.request.urlopen(req, timeout=self.timeout) as resp:
                    resp_headers = {k.lower(): v for k, v in resp.headers.items()}
                    return resp.status, resp_headers, resp.read()
            except urllib.error.HTTPError as err:
                if allow_404 and err.code == 404:
                    return 404, {k.lower(): v for k, v in err.headers.items()}, b""
                if err.code == 401 and attempt_auth:
                    attempt_auth = False
                    challenge = err.headers.get("WWW-Authenticate", "")
                    scheme, params = _parse_www_authenticate(challenge)
                    if scheme == "bearer":
                        token = self._fetch_bearer_token(registry, params)
                        req_headers["Authorization"] = f"Bearer {token}"
                        continue
                    if scheme == "basic":
                        basic = self._basic_header(registry)
                        if basic:
                            req_headers["Authorization"] = basic
                            continue
                body = err.read().decode("utf-8", errors="replace")[:400]
                raise RuntimeError(
                    f"OCI {method} {url} failed with HTTP {err.code}: {body}"
                ) from err

    def get_manifest(self, ref: ImageReference) -> tuple[str, str, bytes]:
        """Return (media_type, verified_digest, raw_bytes) for a manifest or index."""
        tag_or_digest = ref.digest or ref.tag
        if not tag_or_digest:
            raise ValueError(f"reference {ref.reference!r} has neither tag nor digest")
        url = f"{ref.scheme}://{ref.api_host}/v2/{ref.repository}/manifests/{tag_or_digest}"
        _, headers, body = self._request(
            ref.registry, "GET", url, headers={"Accept": MANIFEST_ACCEPT},
        )
        computed = f"sha256:{hashlib.sha256(body).hexdigest()}"
        header_digest = headers.get("docker-content-digest")
        if header_digest and header_digest != computed:
            raise RuntimeError(
                f"{ref.reference} returned Docker-Content-Digest {header_digest}, "
                f"but manifest bytes hash to {computed}"
            )
        if ref.digest and computed != ref.digest:
            raise RuntimeError(
                f"{ref.reference} manifest bytes hash to {computed}, expected {ref.digest}"
            )
        media_type = headers.get("content-type", "").split(";", 1)[0].strip()
        if not media_type:
            media_type = json.loads(body.decode("utf-8")).get("mediaType", "")
        return media_type, computed, body

    def head_manifest_digest(self, ref: ImageReference) -> str | None:
        """Return the remote manifest digest, or None if the tag/digest does not exist."""
        tag_or_digest = ref.digest or ref.tag
        if not tag_or_digest:
            raise ValueError(f"reference {ref.reference!r} has neither tag nor digest")
        url = f"{ref.scheme}://{ref.api_host}/v2/{ref.repository}/manifests/{tag_or_digest}"
        status, headers, _ = self._request(
            ref.registry,
            "HEAD",
            url,
            headers={"Accept": MANIFEST_ACCEPT},
            allow_404=True,
        )
        if status == 404:
            return None
        digest = headers.get("docker-content-digest", "")
        if DIGEST_RE.fullmatch(digest):
            return digest
        # Some registries omit Docker-Content-Digest on HEAD; fall back to GET.
        _, computed, _ = self.get_manifest(ref)
        return computed

    def put_manifest(self, ref: ImageReference, media_type: str, body: bytes) -> str:
        """Upload raw manifest bytes verbatim and verify the returned digest matches."""
        tag_or_digest = ref.digest or ref.tag
        if not tag_or_digest:
            raise ValueError(f"reference {ref.reference!r} has neither tag nor digest")
        expected = f"sha256:{hashlib.sha256(body).hexdigest()}"
        url = f"{ref.scheme}://{ref.api_host}/v2/{ref.repository}/manifests/{tag_or_digest}"
        _, headers, _ = self._request(
            ref.registry,
            "PUT",
            url,
            headers={"Content-Type": media_type},
            data=body,
        )
        returned = headers.get("docker-content-digest")
        if returned and returned != expected:
            raise RuntimeError(
                f"Registry stored {ref.reference} as {returned}, expected byte-exact {expected}"
            )
        return expected

    def delete_manifest(self, ref: ImageReference) -> bool:
        """Delete a manifest by digest. Returns True if deleted, False if already absent."""
        if not ref.digest:
            raise ValueError("OCI manifest deletion requires a @sha256: digest reference")
        url = f"{ref.scheme}://{ref.api_host}/v2/{ref.repository}/manifests/{ref.digest}"
        status, _, _ = self._request(
            ref.registry, "DELETE", url, allow_404=True,
        )
        return status in (200, 202)

    def blob_exists(self, ref: ImageReference, digest: str) -> bool:
        url = f"{ref.scheme}://{ref.api_host}/v2/{ref.repository}/blobs/{digest}"
        status, _, _ = self._request(ref.registry, "HEAD", url, allow_404=True)
        return status == 200

    def copy_blob(self, src: ImageReference, dst: ImageReference, digest: str) -> None:
        """Ensure blob `digest` exists in `dst`, using same-registry mount when possible."""
        if self.blob_exists(dst, digest):
            return
        # Fast path: cross-repository mount within the same registry.
        if src.api_host == dst.api_host:
            mount_url = (
                f"{dst.scheme}://{dst.api_host}/v2/{dst.repository}/blobs/uploads/"
                f"?mount={urllib.parse.quote(digest, safe='')}"
                f"&from={urllib.parse.quote(src.repository, safe='/')}"
            )
            try:
                status, _, _ = self._request(dst.registry, "POST", mount_url)
                if status == 201:
                    return
            except RuntimeError:
                pass
        # Fallback: download blob from source, verify SHA-256, and upload to destination.
        src_url = f"{src.scheme}://{src.api_host}/v2/{src.repository}/blobs/{digest}"
        _, _, payload = self._request(src.registry, "GET", src_url)
        actual = f"sha256:{hashlib.sha256(payload).hexdigest()}"
        if actual != digest:
            raise RuntimeError(
                f"Blob {digest} from {src.name} failed integrity check (got {actual})"
            )
        init_url = f"{dst.scheme}://{dst.api_host}/v2/{dst.repository}/blobs/uploads/"
        status, headers, _ = self._request(dst.registry, "POST", init_url)
        if status not in (200, 202):
            raise RuntimeError(f"Unexpected upload initiation status {status} for {dst.name}")
        location = headers.get("location")
        if not location:
            raise RuntimeError(f"Registry did not return upload Location header for {dst.name}")
        upload_url = urllib.parse.urljoin(f"{dst.scheme}://{dst.api_host}", location)
        sep = "&" if "?" in upload_url else "?"
        finish_url = f"{upload_url}{sep}digest={urllib.parse.quote(digest, safe='')}"
        self._request(
            dst.registry,
            "PUT",
            finish_url,
            headers={"Content-Type": "application/octet-stream"},
            data=payload,
        )

    def copy_image(
        self,
        source: str | ImageReference,
        destination: str | ImageReference,
        *,
        expected_digest: str | None = None,
        copy_cosign_artifacts: bool = False,
    ) -> dict:
        """Byte-exact copy of an image or multi-arch index from source to destination."""
        src = parse_reference(source) if isinstance(source, str) else source
        dst = parse_reference(destination) if isinstance(destination, str) else destination
        media_type, digest, raw = self.get_manifest(src)
        if expected_digest and digest != expected_digest:
            raise RuntimeError(
                f"Source {src.reference} resolved to {digest}, expected {expected_digest}"
            )
        doc = json.loads(raw.decode("utf-8"))
        platforms: dict[str, str] = {}

        if media_type in INDEX_MEDIA_TYPES or isinstance(doc.get("manifests"), list):
            for entry in doc.get("manifests") or []:
                child_digest = entry.get("digest", "")
                if not DIGEST_RE.fullmatch(child_digest):
                    raise RuntimeError(f"Invalid child manifest digest {child_digest!r} in {src.reference}")
                child_src = ImageReference(registry=src.registry, repository=src.repository, digest=child_digest)
                child_dst = ImageReference(registry=dst.registry, repository=dst.repository, digest=child_digest)
                self.copy_image(child_src, child_dst, expected_digest=child_digest)
                plat = entry.get("platform") or {}
                os_name, arch = plat.get("os"), plat.get("architecture")
                if os_name and arch and os_name != "unknown" and arch != "unknown":
                    platforms[f"{os_name}/{arch}"] = child_digest
        else:
            config_digest = (doc.get("config") or {}).get("digest")
            if config_digest:
                self.copy_blob(src, dst, config_digest)
            for layer in doc.get("layers") or []:
                layer_digest = layer.get("digest")
                if layer_digest:
                    self.copy_blob(src, dst, layer_digest)

        stored_digest = self.put_manifest(dst, media_type, raw)
        verified_digest = self.head_manifest_digest(dst)
        if verified_digest != digest or stored_digest != digest:
            raise RuntimeError(
                f"Destination {dst.reference} verification failed: expected {digest}, "
                f"stored {stored_digest}, head {verified_digest}"
            )

        copied_cosign: list[str] = []
        if copy_cosign_artifacts:
            hex_part = digest.split(":", 1)[1]
            for suffix in COSIGN_ARTIFACT_SUFFIXES:
                artifact_tag = f"sha256-{hex_part}{suffix}"
                src_art = ImageReference(registry=src.registry, repository=src.repository, tag=artifact_tag)
                if self.head_manifest_digest(src_art) is not None:
                    dst_art = ImageReference(registry=dst.registry, repository=dst.repository, tag=artifact_tag)
                    self.copy_image(src_art, dst_art, copy_cosign_artifacts=False)
                    copied_cosign.append(artifact_tag)

        return {
            "source": src.reference,
            "destination": dst.reference,
            "mediaType": media_type,
            "digest": digest,
            "platforms": platforms,
            "cosignArtifacts": copied_cosign,
        }

    def inspect_platforms(self, reference: str | ImageReference) -> tuple[str, dict[str, str]]:
        """Return (top_level_digest, {os/arch: child_digest}) for a remote manifest."""
        ref = parse_reference(reference) if isinstance(reference, str) else reference
        media_type, digest, raw = self.get_manifest(ref)
        doc = json.loads(raw.decode("utf-8"))
        platforms: dict[str, str] = {}
        if media_type in INDEX_MEDIA_TYPES or isinstance(doc.get("manifests"), list):
            for entry in doc.get("manifests") or []:
                plat = entry.get("platform") or {}
                os_name, arch = plat.get("os"), plat.get("architecture")
                child_digest = entry.get("digest", "")
                if os_name and arch and os_name != "unknown" and arch != "unknown" and DIGEST_RE.fullmatch(child_digest):
                    platforms[f"{os_name}/{arch}"] = child_digest
        else:
            config_digest = (doc.get("config") or {}).get("digest")
            if config_digest:
                cfg_url = f"{ref.scheme}://{ref.api_host}/v2/{ref.repository}/blobs/{config_digest}"
                _, _, cfg_bytes = self._request(ref.registry, "GET", cfg_url)
                cfg = json.loads(cfg_bytes.decode("utf-8"))
                os_name, arch = cfg.get("os"), cfg.get("architecture")
                if os_name and arch:
                    platforms[f"{os_name}/{arch}"] = digest
        return digest, platforms
