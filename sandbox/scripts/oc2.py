#!/usr/bin/env python3
"""Host-side one-command OpenCode v2 launcher using Docker Sandboxes.

Source configuration is exported from dotfiles-ai/apm.yml. No credential, MCP,
provider, or OpenCode v1 runtime files are copied. Host/workspace mounts are
not requested. Existing unrelated sandboxes are never modified.
"""
from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
import getpass
import hashlib
import importlib
import json
import os
import pathlib
import platform
import re
import secrets
import shutil
import stat
import subprocess
import sys
import tarfile
import tempfile
from typing import TYPE_CHECKING, Final, Literal
from urllib.parse import urlsplit

import yaml
import oc2_host_broker
import oc2_host_broker_runtime
import oc2_network_gate
from oc2_oauth_bundle import oauth_helper_source
from oc2_native import parse_apm_native
from oc2_identity import (
    Phase4RuntimeIdentity,
    phase4_generator_fingerprint,
    phase4_runtime_identity_sha256,
    runtime_identity_sha256,
    unified_runtime_identity_sha256,
    verification_generator_fingerprint,
)

if TYPE_CHECKING:
    from sandbox.scripts.oc2_session import Session
    from sandbox.scripts.oc2_workspace import Manifest as WorkspaceManifest

HERE = pathlib.Path(__file__).resolve().parent
REPO_ROOT = HERE.parents[1]
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))
VERSION = '2.2.5'
ROOT = '/home/agent/workspace/oc2'
SHELL_WORKLOAD: Final[str] = 'docker.io/docker/sbx-kit-shell:1.0.0'
SHELL_WORKLOAD_REPOSITORY: Final[str] = 'docker.io/docker/sbx-kit-shell'
_OFFLINE_ACCEPTANCE_GUEST = 'offline-acceptance-guest'
_OFFLINE_ACCEPTANCE_CHANGE = 'oc2-offline-acceptance.txt'
_OFFLINE_ACCEPTANCE_CONTENT = b'offline acceptance fixture change\n'
_OFFLINE_ACCEPTANCE_SANDBOX_ID = '00000000-0000-4000-8000-000000000001'
_SANDBOX_ACCEPTANCE_NAME = 'oc2-daily-acceptance'
_SANDBOX_ACCEPTANCE_FIXTURE = 'oc2-daily-acceptance.txt'
_SANDBOX_ACCEPTANCE_CONTENT = b'OC2_DAILY_ACCEPTANCE_FIXTURE_V1'
_SANDBOX_ACCEPTANCE_GUEST_SCRIPT = '''import hashlib, os, stat, sys

expected = b"OC2_DAILY_ACCEPTANCE_FIXTURE_V1"
if len(sys.argv) != 3:
    raise SystemExit("invalid acceptance fixture request")
operation, path = sys.argv[1:]
if operation == "create":
    flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags, 0o600)
    with os.fdopen(descriptor, "wb") as stream:
        stream.write(expected)
elif operation == "verify":
    flags = os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0)
    descriptor = os.open(path, flags)
    with os.fdopen(descriptor, "rb") as stream:
        metadata = os.fstat(stream.fileno())
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size != len(expected):
            raise SystemExit("acceptance fixture identity mismatch")
        actual = stream.read(len(expected) + 1)
    if actual != expected:
        raise SystemExit("acceptance fixture content mismatch")
else:
    raise SystemExit("invalid acceptance fixture operation")
print(hashlib.sha256(expected).hexdigest())
'''
HOST_BROKER_SHELL_WORKLOAD: Final[str] = (
    'docker.io/sbx/shell@sha256:89ed5d63def6bfb2373d408e3ab6ad55aa5c010f884a182a78299fcf85ea42d1'
)
CLI_ASSET_URL: Final[str] = (
    'https://github.com/anomalyco/opencode/releases/download/v2.2.5/'
    'opencode-linux-x64.tar.gz'
)
CLI_ASSET_SIZE: Final[int] = 119_196_162
CLI_ASSET_SHA256: Final[str] = '09f44302c10fd036912f59c81fd1aef5df45dd06f649197f9dfc9bbe2a79614e'
CLI_BINARY_SIZE: Final[int] = 252_713_136
CLI_ARCHIVE_DIR: Final[pathlib.Path] = (
    pathlib.Path.home() / '.cache' / 'oc2' / 'cli-archives'
)
CLI_ARCHIVE_NAME: Final[str] = 'opencode-linux-x64.tar.gz'
CLI_REDIRECT_HOSTS: Final[frozenset[str]] = frozenset({
    'github.com',
    'release-assets.githubusercontent.com',
    'objects.githubusercontent.com',
})
NAME_RE = re.compile(r'^[A-Za-z0-9][A-Za-z0-9.-]{0,61}[A-Za-z0-9]$')
CF_GATEWAY_PROVIDER_ID: Final[str] = 'cloudflare-ai-gateway-custom'
CLOUDFLARE_SECRET_NAME: Final[str] = 'cloudflare-ai-gateway'
CLOUDFLARE_TOKEN_PLACEHOLDER: Final[str] = 'proxy-managed'
OPENAI_ACCESS_TOKEN_SENTINEL: Final[str] = 'oai-oat01-proxy-managed'
OPENAI_REFRESH_TOKEN_SENTINEL: Final[str] = 'oai-ort01-proxy-managed'
PINNED = (
    '/opt/oc2/bin/opencode',
)

DESTINATION_CHECK_SCRIPT = '''import errno, os, stat, sys
path = sys.argv[1] if len(sys.argv) == 2 else ""
parts = path.split("/")
if not path.startswith("/") or len(parts) < 3 or any(p in ("", ".", "..") for p in parts[1:]):
    sys.exit(12)
fd = None
try:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    for part in parts[1:-1]:
        try:
            child = os.open(part, flags, dir_fd=fd)
        except FileNotFoundError as exc:
            sys.exit(0 if exc.errno == errno.ENOENT else 11)
        os.close(fd)
        fd = child
    try:
        mode = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False).st_mode
    except FileNotFoundError as exc:
        sys.exit(0 if exc.errno == errno.ENOENT else 11)
    sys.exit(
        10 if stat.S_ISREG(mode)
        else 13 if stat.S_ISDIR(mode)
        else 12
    )
except OSError as exc:
    sys.exit(12 if exc.errno in (errno.ELOOP, errno.ENOTDIR) else 11)
finally:
    if fd is not None:
        os.close(fd)
'''

DIRECTORY_DESTINATION_CHECK_SCRIPT = '''import errno, os, stat, sys
path = sys.argv[1] if len(sys.argv) == 2 else ""
parts = path.split("/")
if not path.startswith("/") or len(parts) < 3 or any(p in ("", ".", "..") for p in parts[1:]):
    sys.exit(12)
fd = None
try:
    flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
    fd = os.open("/", flags)
    for part in parts[1:-1]:
        try:
            child = os.open(part, flags, dir_fd=fd)
        except FileNotFoundError as exc:
            sys.exit(0 if exc.errno == errno.ENOENT else 11)
        os.close(fd)
        fd = child
    try:
        mode = os.stat(parts[-1], dir_fd=fd, follow_symlinks=False).st_mode
    except FileNotFoundError as exc:
        sys.exit(0 if exc.errno == errno.ENOENT else 11)
    sys.exit(10 if stat.S_ISDIR(mode) else 12)
except OSError as exc:
    sys.exit(12 if exc.errno in (errno.ELOOP, errno.ENOTDIR) else 11)
finally:
    if fd is not None:
        os.close(fd)
'''

CLI_FILE_METADATA_CHECK_SCRIPT: Final[str] = '''import os, stat, sys
path = sys.argv[1] if len(sys.argv) == 2 else ""
if path != "/opt/oc2/bin/opencode": sys.exit(12)
try:
    for directory in ("/opt/oc2", "/opt/oc2/bin"):
        info = os.lstat(directory)
        if (not stat.S_ISDIR(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o700):
            sys.exit(12)
    info = os.lstat(path)
except OSError:
    sys.exit(11)
if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
        or stat.S_IMODE(info.st_mode) != 0o700):
    sys.exit(12)
'''



@dataclass(frozen=True, slots=True)
class CloudflareGatewayRuntime:
    """Validated non-secret identifiers for the configured Cloudflare Gateway."""

    account_id: str
    gateway_id: str


@dataclass(frozen=True, slots=True)
class SandboxLaunch:
    name: str
    digest: str
    cli: str
    workspace: str
    config_file: pathlib.Path
    cloudflare: CloudflareGatewayRuntime | None = None
    assets_file: pathlib.Path | None = None
    assets_sha: str | None = None
    bundle: pathlib.Path | None = None
    manifest_sha: str | None = None
    phase4_plugin_file: pathlib.Path | None = None
    phase4_plugins_sha: str | None = None
    superpowers_source: pathlib.Path | None = None


@dataclass(frozen=True, slots=True)
class HostBrokerLaunch:
    """Explicit opt-in Host Broker connection; carries the one-shot capability."""

    selection: oc2_host_broker.HostBrokerSelection
    capability: oc2_host_broker.Capability
    artifacts: oc2_host_broker_runtime.VerifiedArtifacts
    ca_certificate: oc2_host_broker.BrokerCaCertificate
    prompt: str


@dataclass(frozen=True, slots=True)
class Phase4ArtifactPaths:
    akane: pathlib.Path
    sibyl: pathlib.Path


@dataclass(frozen=True, slots=True)
class Phase4RuntimeRequest:
    sandbox: str
    superpowers_plugin_dir: pathlib.Path
    artifacts: Phase4ArtifactPaths


@dataclass(frozen=True, slots=True)
class VerifiedFileTransfer:
    """Describe a Guest file copy whose destination and content must be verified."""

    source: pathlib.Path
    destination: str
    sha256: str
    unsafe_message: str
    unknown_status_message: str
    mismatch_message: str


class Stop(Exception):
    pass


class HostBrokerCleanupPartial(Stop):
    """A Task-owned Host Broker resource could not be proven clean."""


class SandboxCommandTimeout(Stop):
    pass


def credential_mixin_spec(name: str) -> bytes:
    """Serialize the proxy credential bindings without embedding credentials."""
    if re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}', name) is None:
        raise Stop('invalid credential Mixin name')
    spec = {
        'schemaVersion': '3',
        'kind': 'mixin',
        'displayName': name,
        'capabilities': [
            {
                'type': 'com.docker.sandbox/credential@1',
                'config': {
                  'service': 'openai',
                  'phase': 'runtime',
                  'oauth': {
                    'tokenEndpoint': {
                        'host': 'auth.openai.com',
                        'path': '/oauth/token',
                    },
                    'resourceHosts': ['chatgpt.com'],
                    'sentinels': {
                        'accessToken': OPENAI_ACCESS_TOKEN_SENTINEL,
                        'refreshToken': OPENAI_REFRESH_TOKEN_SENTINEL,
                    },
                    'credentialFile': {
                        'path': '~/.local/share/opencode/auth.json',
                        'structure': {
                            'openai': {
                                'type': 'oauth',
                                'access': '{{.AccessToken}}',
                                'refresh': '{{.RefreshToken}}',
                                'expires': '{{.ExpiresAt}}',
                            },
                        },
                    },
                  },
                },
            },
            {
                'type': 'com.docker.sandbox/credential@1',
                'optional': True,
                'config': {
                  'service': 'cloudflare-ai-gateway',
                  'phase': 'runtime',
                  'apiKey': {
                    'name': 'OC_CF_API_TOKEN',
                    'proxyManaged': True,
                    'inject': [{
                        'domain': 'gateway.ai.cloudflare.com',
                        'header': 'cf-aig-authorization',
                        'format': 'Bearer %s',
                    }],
                  },
                },
            },
            {
              'type': 'com.docker.sandbox/network-policy@1',
              'config': {
                'runtime': {
                'allow': [
                    'auth.openai.com',
                    'chatgpt.com',
                    'gateway.ai.cloudflare.com',
                ],
                },
              },
            },
        ],
    }
    return b'# syntax=docker/sandbox-kit:3\n' + yaml.safe_dump(spec, sort_keys=False).encode('utf-8')


def opencode_cli_mixin_spec() -> bytes:
    """Copy the verified standalone CLI into the Kit without network installs."""
    build = (
        'FROM scratch\n'
        'COPY --chmod=0755 opencode '
        '/opt/oc2/bin/opencode\n'
    )
    spec = {
        'schemaVersion': '3',
        'kind': 'mixin',
        'displayName': 'oc2-opencode-cli-2.2.5',
        'provides': [f'opencode-cli@{VERSION}'],
        'build': build,
    }
    return b'# syntax=docker/sandbox-kit:3\n' + yaml.safe_dump(
        spec, sort_keys=False,
    ).encode('utf-8')


def _copy_local_cli_archive(source: pathlib.Path, destination: pathlib.Path) -> None:
    if not source.is_absolute():
        raise Stop('local OpenCode archive path is unsafe')
    archive_root = pathlib.Path(os.path.abspath(CLI_ARCHIVE_DIR))
    source_path = pathlib.Path(os.path.abspath(source))
    try:
        source_path.relative_to(archive_root)
    except ValueError:
        raise Stop('local OpenCode archive is outside the dedicated archive directory') from None
    if source_path != archive_root / CLI_ARCHIVE_NAME:
        raise Stop('local OpenCode archive must be the pinned archive path')
    if (any(path.is_symlink() for path in (archive_root, *archive_root.parents))
            or any(path.is_symlink() for path in source_path.parents)):
        raise Stop('local OpenCode archive path is unsafe')
    archive_root_fd: int | None = None
    try:
        archive_root_fd = os.open(
            archive_root,
            os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
        )
        archive_root_info = os.fstat(archive_root_fd)
    except OSError:
        if archive_root_fd is not None:
            os.close(archive_root_fd)
        raise Stop('dedicated local OpenCode archive directory is unavailable') from None
    if (not stat.S_ISDIR(archive_root_info.st_mode)
            or archive_root_info.st_uid != os.geteuid()
            or stat.S_IMODE(archive_root_info.st_mode) != 0o700):
        os.close(archive_root_fd)
        raise Stop('dedicated local OpenCode archive directory is unsafe')
    source_fd: int | None = None
    destination_fd: int | None = None
    try:
        source_fd = os.open(
            CLI_ARCHIVE_NAME,
            os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, 'O_CLOEXEC', 0),
            dir_fd=archive_root_fd,
        )
        before = os.fstat(source_fd)
        if not stat.S_ISREG(before.st_mode) or before.st_size != CLI_ASSET_SIZE:
            raise Stop('local OpenCode archive size or type mismatch')
        flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0)
        destination_fd = os.open(destination, flags, 0o600)
        os.fchmod(destination_fd, 0o600)
        total = 0
        with os.fdopen(destination_fd, 'wb', closefd=False) as output:
            while chunk := os.read(source_fd, 1024 * 1024):
                total += len(chunk)
                if total > CLI_ASSET_SIZE:
                    raise Stop('local OpenCode archive size mismatch')
                output.write(chunk)
            output.flush()
            os.fsync(destination_fd)
        after = os.fstat(source_fd)
        before_identity = (
            before.st_dev, before.st_ino, before.st_size,
            before.st_mtime_ns, before.st_ctime_ns,
        )
        after_identity = (
            after.st_dev, after.st_ino, after.st_size,
            after.st_mtime_ns, after.st_ctime_ns,
        )
        current_path = os.stat(
            CLI_ARCHIVE_NAME, dir_fd=archive_root_fd, follow_symlinks=False,
        )
        if not stat.S_ISREG(current_path.st_mode):
            raise Stop('local OpenCode archive path changed during verification')
        path_identity = (
            current_path.st_dev, current_path.st_ino, current_path.st_size,
            current_path.st_mtime_ns, current_path.st_ctime_ns,
        )
        copied = os.fstat(destination_fd)
        if before_identity != after_identity or before_identity != path_identity:
            raise Stop('local OpenCode archive changed during verification')
        if total != CLI_ASSET_SIZE:
            raise Stop('local OpenCode archive size mismatch')
        if (not stat.S_ISREG(copied.st_mode) or copied.st_size != CLI_ASSET_SIZE
                or stat.S_IMODE(copied.st_mode) != 0o600 or copied.st_nlink != 1):
            raise Stop('local OpenCode archive copy is unsafe')
    except OSError as exc:
        raise Stop('local OpenCode archive could not be read safely') from exc
    finally:
        if destination_fd is not None:
            os.close(destination_fd)
        if source_fd is not None:
            os.close(source_fd)
        if archive_root_fd is not None:
            os.close(archive_root_fd)


def download_verified_cli(
    destination: pathlib.Path,
    *,
    local_archive: pathlib.Path | None = None,
) -> pathlib.Path:
    """Verify and extract the pinned CLI from a local archive or HTTPS download."""
    if (sys.platform != 'linux' or platform.machine().lower() not in
            ('x86_64', 'amd64')):
        raise Stop('pinned OpenCode release asset requires Linux x86-64')
    if (destination.is_symlink() or not destination.is_dir()
            or destination.stat().st_mode & 0o077):
        raise Stop('official CLI download requires a private temporary directory')
    if any(destination.iterdir()):
        raise Stop('official CLI temporary directory must be empty')
    archive_path = destination / 'opencode-linux-x64.tar.gz'
    binary_path = destination / 'opencode'
    binary_created = False
    try:
        if local_archive is not None:
            _copy_local_cli_archive(local_archive, archive_path)
        else:
            curl = shutil.which('curl')
            if curl is None:
                raise Stop('curl is required to download the official OpenCode release')
            command = [
                curl, '--disable', '--fail', '--location', '--max-redirs', '5',
                '--proto', '=https', '--proto-redir', '=https', '--tlsv1.2',
                '--connect-timeout', '20', '--max-time', '240', '--max-filesize',
                str(CLI_ASSET_SIZE), '--silent', '--show-error', '--output',
                str(archive_path), '--write-out',
                '\nOC2_HTTP_STATUS=%{http_code}\nOC2_FINAL_URL=%{url_effective}\n',
                CLI_ASSET_URL,
            ]
            try:
                result = subprocess.run(
                    command, capture_output=True, text=True, check=False, timeout=300,
                )
            except subprocess.TimeoutExpired as exc:
                raise Stop('official OpenCode release download timed out') from exc
            except OSError as exc:
                raise Stop('official OpenCode release download could not run') from exc

            fields = dict(
                line.split('=', 1) for line in result.stdout.splitlines()
                if line.startswith(('OC2_HTTP_STATUS=', 'OC2_FINAL_URL='))
            )
            if result.returncode != 0:
                if result.returncode == 6:
                    raise Stop('official OpenCode release download failed: Host DNS resolution failed')
                if result.returncode == 7:
                    raise Stop('official OpenCode release download failed: Host connection failed')
                if result.returncode == 28:
                    raise Stop('official OpenCode release download timed out')
                raise Stop(f'official OpenCode release download failed (curl exit {result.returncode})')
            if fields.get('OC2_HTTP_STATUS') != '200':
                raise Stop('official OpenCode release returned an unexpected HTTP status')
            final_url = urlsplit(fields.get('OC2_FINAL_URL', ''))
            if (final_url.scheme != 'https'
                    or (final_url.hostname or '').lower() not in CLI_REDIRECT_HOSTS):
                raise Stop('official OpenCode release redirected to an untrusted host')
        if archive_path.stat().st_size != CLI_ASSET_SIZE:
            raise Stop('official OpenCode release asset size mismatch')

        archive_hash = hashlib.sha256()
        with archive_path.open('rb') as archive_file:
            for chunk in iter(lambda: archive_file.read(1024 * 1024), b''):
                archive_hash.update(chunk)
        if archive_hash.hexdigest() != CLI_ASSET_SHA256:
            raise Stop('official OpenCode release integrity verification failed')

        with tarfile.open(archive_path, 'r:gz') as archive:
            members = archive.getmembers()
            if len(members) != 1:
                raise Stop('official OpenCode archive contents are invalid')
            member = members[0]
            member_path = pathlib.PurePosixPath(member.name)
            if (member.name != 'opencode' or member_path.is_absolute()
                    or '..' in member_path.parts or not member.isfile()
                    or not (member.mode & 0o111)
                    or member.size != CLI_BINARY_SIZE):
                raise Stop('official OpenCode archive contents are invalid')
            source = archive.extractfile(member)
            if source is None:
                raise Stop('official OpenCode executable is missing from its archive')
            flags = os.O_WRONLY | os.O_CREAT | os.O_EXCL
            if hasattr(os, 'O_NOFOLLOW'):
                flags |= os.O_NOFOLLOW
            fd = os.open(binary_path, flags, 0o600)
            binary_created = True
            with os.fdopen(fd, 'wb') as binary_file:
                extracted = 0
                while chunk := source.read(1024 * 1024):
                    extracted += len(chunk)
                    if extracted > member.size:
                        raise Stop('official OpenCode executable exceeds its archive size')
                    binary_file.write(chunk)
                if extracted != member.size:
                    raise Stop('official OpenCode executable is truncated')
        archive_path.unlink()
        return binary_path
    except Stop:
        archive_path.unlink(missing_ok=True)
        if binary_created:
            binary_path.unlink(missing_ok=True)
        raise
    except (OSError, tarfile.TarError, ValueError) as exc:
        archive_path.unlink(missing_ok=True)
        if binary_created:
            binary_path.unlink(missing_ok=True)
        raise Stop('official OpenCode release artifact could not be validated') from exc


def _sha256_verified_cli(path: pathlib.Path) -> str:
    descriptor: int | None = None
    try:
        descriptor = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
        before = os.fstat(descriptor)
        if (not stat.S_ISREG(before.st_mode) or before.st_size != CLI_BINARY_SIZE
                or stat.S_IMODE(before.st_mode) != 0o600 or before.st_nlink != 1):
            raise Stop('verified OpenCode CLI binary is unsafe')
        digest = hashlib.sha256()
        total = 0
        with os.fdopen(descriptor, 'rb') as binary:
            descriptor = None
            while chunk := binary.read(1024 * 1024):
                total += len(chunk)
                if total > CLI_BINARY_SIZE:
                    raise Stop('verified OpenCode CLI binary exceeds its fixed size')
                digest.update(chunk)
            after = os.fstat(binary.fileno())
        current = path.lstat()
        if (total != CLI_BINARY_SIZE or not stat.S_ISREG(current.st_mode)
                or current.st_dev != before.st_dev or current.st_ino != before.st_ino
                or current.st_size != before.st_size or current.st_mtime_ns != before.st_mtime_ns
                or after.st_size != before.st_size or after.st_mtime_ns != before.st_mtime_ns):
            raise Stop('verified OpenCode CLI binary changed during hashing')
        return digest.hexdigest()
    except Stop:
        raise
    except OSError as exc:
        raise Stop('verified OpenCode CLI binary could not be read safely') from exc
    finally:
        if descriptor is not None:
            os.close(descriptor)


def cloudflare_gateway_runtime(
    config_file: pathlib.Path,
    account_id: str | None,
    gateway_id: str | None,
) -> CloudflareGatewayRuntime | None:
    """Return validated Cloudflare IDs when the Custom Gateway provider is selected."""
    if config_file.is_symlink() or not config_file.is_file():
        raise Stop('generated OpenCode config is missing or unsafe')
    try:
        config = json.loads(config_file.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Stop('generated OpenCode config could not be read') from exc
    if not isinstance(config, dict):
        raise Stop('generated OpenCode config is not an object')
    providers = config.get('providers', {})
    if not isinstance(providers, dict):
        raise Stop('generated OpenCode provider selection is invalid')
    if CF_GATEWAY_PROVIDER_ID not in providers:
        return None
    if not isinstance(providers[CF_GATEWAY_PROVIDER_ID], dict):
        raise Stop('generated Cloudflare provider selection is invalid')
    if (not isinstance(account_id, str)
            or re.fullmatch(r'[0-9a-fA-F]{32}', account_id) is None
            or not isinstance(gateway_id, str)
            or re.fullmatch(r'[a-z0-9][a-z0-9-]{0,63}', gateway_id) is None):
        raise Stop('Cloudflare runtime identifiers are missing or invalid')
    return CloudflareGatewayRuntime(account_id=account_id, gateway_id=gateway_id)


def configure_cloudflare_provider(
    config_file: pathlib.Path,
    *,
    include_cloudflare: bool,
) -> bool:
    """Expose the Gateway provider only when explicitly requested or defaulted."""
    if config_file.is_symlink() or not config_file.is_file():
        raise Stop('generated OpenCode config is missing or unsafe')
    try:
        config = json.loads(config_file.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Stop('generated OpenCode config could not be read') from exc
    if not isinstance(config, dict):
        raise Stop('generated OpenCode config is not an object')
    providers = config.get('providers', {})
    if not isinstance(providers, dict):
        raise Stop('generated OpenCode provider selection is invalid')
    cloudflare_provider = providers.get(CF_GATEWAY_PROVIDER_ID)
    if cloudflare_provider is not None and not isinstance(cloudflare_provider, dict):
        raise Stop('generated Cloudflare provider selection is invalid')

    default_model = config.get('model')
    default_uses_cloudflare = (
        isinstance(default_model, str)
        and default_model.partition('/')[0] == CF_GATEWAY_PROVIDER_ID
    )
    if include_cloudflare or default_uses_cloudflare:
        if cloudflare_provider is None:
            raise Stop('Cloudflare Gateway mode has no configured provider')
        return True
    if cloudflare_provider is None:
        return False

    agents = config.get('agents', {})
    if not isinstance(agents, dict):
        raise Stop('generated OpenCode Native Agent selection is invalid')
    for agent in agents.values():
        if not isinstance(agent, dict):
            raise Stop('generated OpenCode Native Agent selection is invalid')
        agent_model = agent.get('model')
        if (isinstance(agent_model, str)
                and agent_model.partition('/')[0] == CF_GATEWAY_PROVIDER_ID):
            raise Stop('Agent model requires explicit Cloudflare Gateway selection')

    policies = config.get('policies', [])
    if not isinstance(policies, list) or any(not isinstance(policy, dict) for policy in policies):
        raise Stop('generated OpenCode provider policies are invalid')
    config['providers'] = {
        provider_id: provider
        for provider_id, provider in providers.items()
        if provider_id != CF_GATEWAY_PROVIDER_ID
    }
    config['policies'] = [
        policy for policy in policies
        if policy.get('resource') != CF_GATEWAY_PROVIDER_ID
    ]
    try:
        config_file.write_text(
            json.dumps(config, ensure_ascii=False, indent=2) + '\n',
            encoding='utf-8',
        )
    except OSError as exc:
        raise Stop('generated OpenCode config could not be prepared') from exc
    return False


def _cloudflare_secret_scope(
    listing: str,
    sandbox_name: str,
) -> Literal['sandbox', 'global'] | None:
    """Parse only scope metadata for the Cloudflare service secret."""
    try:
        document = json.loads(listing)
    except json.JSONDecodeError:
        raise Stop('Cloudflare credential listing JSON is invalid') from None
    if not isinstance(document, dict) or set(document) != {'secrets'}:
        raise Stop('Cloudflare credential listing JSON schema is unsupported')
    entries = document['secrets']
    if not isinstance(entries, list):
        raise Stop('Cloudflare credential listing JSON schema is invalid')

    scopes: set[Literal['sandbox', 'global']] = set()
    expected_fields = {'name', 'scope', 'secret', 'type'}
    for entry in entries:
        if not isinstance(entry, dict) or set(entry) != expected_fields:
            raise Stop('Cloudflare credential entry schema is unsupported')
        name = entry['name']
        scope = entry['scope']
        secret_type = entry['type']
        if (not isinstance(name, str) or not isinstance(scope, str)
                or not isinstance(entry['secret'], str)
                or not isinstance(secret_type, str)):
            raise Stop('Cloudflare credential entry schema is invalid')
        if name != CLOUDFLARE_SECRET_NAME:
            continue
        if secret_type != 'service':
            raise Stop('Cloudflare credential type is unexpected')
        if scope == sandbox_name:
            scopes.add('sandbox')
        elif scope in ('(global)', 'global'):
            scopes.add('global')
        else:
            raise Stop('Cloudflare credential scope is unexpected')

    if 'sandbox' in scopes:
        return 'sandbox'
    if 'global' in scopes:
        return 'global'
    return None


def _read_cloudflare_secret_scope(
    runner: Runner,
    sandbox_name: str,
    *,
    global_scope: bool,
) -> Literal['sandbox', 'global'] | None:
    command = (
        ('secret', 'ls', '--global', '--service', CLOUDFLARE_SECRET_NAME, '--json')
        if global_scope
        else (
            'secret', 'ls', '--sandbox', sandbox_name,
            '--service', CLOUDFLARE_SECRET_NAME, '--json',
        )
    )
    try:
        listing = runner.sbx(*command, capture=True)
    except Stop:
        raise Stop('Cloudflare credential availability could not be checked') from None
    scope = _cloudflare_secret_scope(listing, sandbox_name)
    expected_scope = 'global' if global_scope else 'sandbox'
    if scope is not None and scope != expected_scope:
        raise Stop('Cloudflare credential listing returned an unexpected scope')
    return scope


def ensure_cloudflare_credential(
    runner: Runner,
    sandbox_name: str,
    *,
    interactive: bool,
) -> Literal['sandbox', 'global']:
    scope = _read_cloudflare_secret_scope(runner, sandbox_name, global_scope=False)
    if scope is not None:
        return scope

    scope = _read_cloudflare_secret_scope(runner, sandbox_name, global_scope=True)
    if scope == 'global':
        return scope

    if not interactive:
        raise Stop('Cloudflare credential is missing; an interactive terminal is required')

    runner.sbx(
        'secret', 'set', CLOUDFLARE_SECRET_NAME, '--sandbox', sandbox_name,
        tty=True,
    )
    scope = _read_cloudflare_secret_scope(runner, sandbox_name, global_scope=False)
    if scope != 'sandbox':
        raise Stop('Cloudflare sandbox-scoped credential was not verified')
    return scope


def requires_external_inference(config_file: pathlib.Path) -> bool:
    """Return whether the exported OpenCode config selects an external provider."""
    if config_file.is_symlink() or not config_file.is_file():
        raise Stop('generated OpenCode config is missing or unsafe')
    try:
        config = json.loads(config_file.read_text(encoding='utf-8'))
    except (OSError, UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise Stop('generated OpenCode config could not be read') from exc
    if not isinstance(config, dict):
        raise Stop('generated OpenCode config is not an object')
    providers = config.get('providers', {})
    if not isinstance(providers, dict):
        raise Stop('generated OpenCode provider selection is invalid')
    return bool(providers)


def operator_command(user: str, *args: str) -> list[str]:
    if user == getpass.getuser():
        return list(args)
    if re.fullmatch(r'[a-z_][a-z0-9_-]*', user) is None:
        raise Stop('invalid Sandbox operator user')
    sudo = shutil.which('sudo')
    if sudo is None:
        raise Stop('sudo is required to use the separate Sandbox operator account')
    return [sudo, '-i', '-u', user, '--', *args]


def run_operator(user: str, *args: str, timeout: int = 30) -> str:
    try:
        result = subprocess.run(
            operator_command(user, *args), check=False, text=True,
            capture_output=True, timeout=timeout,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Stop('Sandbox operator command could not complete') from exc
    if result.returncode != 0:
        raise Stop('Sandbox operator command failed')
    return result.stdout


class Runner:
    def __init__(self, user: str, *, dry_run: bool = False,
                 app_name: str | None = None):
        self.user = user
        self.dry_run = dry_run
        self.app_name = app_name

    def _command(self, *args: str) -> list[str]:
        app = [] if self.app_name is None else ['--app-name', self.app_name]
        return operator_command(self.user, 'sbx', *app, *args)

    def destination_status(self, name: str, destination: str) -> int:
        command = self._command('exec', name, 'python3', '-c',
                                DESTINATION_CHECK_SCRIPT, destination)
        if self.dry_run:
            raise Stop('DESTINATION_CHECK_COMMAND_FAILED')
        try:
            result = subprocess.run(command, check=False, capture_output=True, timeout=180)
        except subprocess.TimeoutExpired as exc:
            raise Stop('DESTINATION_CHECK_TIMEOUT') from exc
        except OSError as exc:
            raise Stop('DESTINATION_CHECK_COMMAND_FAILED') from exc
        return result.returncode

    def directory_status(self, name: str, destination: str) -> int:
        """Check whether a remote path is absent or an existing real directory."""
        command = self._command(
            'exec', name, 'python3', '-c',
            DIRECTORY_DESTINATION_CHECK_SCRIPT, destination,
        )
        if self.dry_run:
            raise Stop('DESTINATION_CHECK_COMMAND_FAILED')
        try:
            result = subprocess.run(command, check=False, capture_output=True, timeout=180)
        except subprocess.TimeoutExpired as exc:
            raise Stop('DESTINATION_CHECK_TIMEOUT') from exc
        except OSError as exc:
            raise Stop('DESTINATION_CHECK_COMMAND_FAILED') from exc
        return result.returncode

    def sbx(self, *args: str, capture: bool = False, tty: bool = False,
            timeout: int | None = 180) -> str:
        command = self._command(*args)
        if self.dry_run:
            print('PLAN: ' + ' '.join(command[:5]) + ' [...]')
            return ''
        try:
            result = subprocess.run(command, check=False, text=True,
                                    capture_output=capture, timeout=None if tty else timeout)
        except subprocess.TimeoutExpired as exc:
            raise SandboxCommandTimeout('sbx command could not complete') from exc
        except OSError as exc:
            raise Stop('sbx command could not complete') from exc
        if result.returncode != 0:
            raise Stop(f'sbx command failed (exit {result.returncode})')
        return result.stdout if capture else ''

    def sbx_result(self, *args: str, timeout: int | None = 180) -> tuple[int, str]:
        if self.dry_run:
            raise Stop('policy checks cannot run in dry-run mode')
        try:
            result = subprocess.run(
                self._command(*args), check=False, text=True,
                capture_output=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise SandboxCommandTimeout('sbx command could not complete') from exc
        except OSError as exc:
            raise Stop('sbx command could not complete') from exc
        return result.returncode, result.stdout

    def sbx_detailed_result(
        self, *args: str, timeout: int | None = 180,
    ) -> tuple[int, str, str]:
        if self.dry_run:
            raise Stop('SBX identity checks cannot run in dry-run mode')
        try:
            result = subprocess.run(
                self._command(*args), check=False, text=True,
                capture_output=True, timeout=timeout,
            )
        except subprocess.TimeoutExpired as exc:
            raise SandboxCommandTimeout('sbx command could not complete') from exc
        except OSError as exc:
            raise Stop('sbx command could not complete') from exc
        return result.returncode, result.stdout, result.stderr

    def sbx_feed(
        self, *args: str, data: bytes, timeout: int | None = None,
    ) -> None:
        """Run sbx with ``data`` on stdin only (never argv/env); no TTY, no capture."""
        command = self._command(*args)
        if self.dry_run:
            print('PLAN: ' + ' '.join(command[:5]) + ' [...]')
            return
        try:
            result = subprocess.run(command, input=data, check=False, timeout=timeout)
        except subprocess.TimeoutExpired as exc:
            raise SandboxCommandTimeout('sbx command could not complete') from exc
        except OSError as exc:
            raise Stop('sbx command could not complete') from exc
        if result.returncode != 0:
            raise Stop(f'sbx command failed (exit {result.returncode})')


def mountless_create_args(
    name: str,
    credential_mixin_path: pathlib.Path,
    cli_mixin_path: pathlib.Path,
    *,
    image_identity: SbxNativeImageIdentity,
) -> list[str]:
    if image_identity.template_id is None:
        raise Stop('SBX_IDENTITY_MISSING: verified Kit template record is required')
    return [
        'create', '--pull', 'never', '--name', name,
        '--kit', str(credential_mixin_path),
        '--kit', str(cli_mixin_path),
        image_identity.create_image_reference,
    ]


@dataclass(frozen=True, slots=True)
class SbxTemplateImage:
    template_id: str
    repository: str
    tag: str
    digest: str
    flavor: str
    created_at: str
    size: int


@dataclass(frozen=True, slots=True)
class SbxNativeImageIdentity:
    requested_kit_reference: str
    resolved_kit_digest: str
    create_image_reference: str
    template_id: str | None
    evidence_source: str
    verification_status: str

    def __post_init__(self) -> None:
        requested = _split_sbx_image_reference(self.requested_kit_reference)
        if self.requested_kit_reference != SHELL_WORKLOAD or requested is None:
            raise Stop('SBX_IDENTITY_MISMATCH: requested workload tag is unexpected')
        if (not isinstance(self.resolved_kit_digest, str)
                or _SBX_DIGEST.fullmatch(self.resolved_kit_digest) is None):
            raise Stop('SBX_IDENTITY_MISSING: Kit digest is missing or invalid')
        if (
            not isinstance(self.create_image_reference, str)
            or self.create_image_reference != (
                requested[0] + '@' + self.resolved_kit_digest
            )
        ):
            raise Stop('SBX_IDENTITY_MISMATCH: Create reference does not bind the Kit digest')
        if (self.template_id is not None
                and (not isinstance(self.template_id, str)
                     or not self.template_id or len(self.template_id) > 512)):
            raise Stop('SBX_IDENTITY_MISSING: SBX Template ID is missing or invalid')
        if (not isinstance(self.evidence_source, str)
                or not self.evidence_source or len(self.evidence_source) > 512):
            raise Stop('SBX_IDENTITY_MISSING: SBX image evidence source is missing')
        if self.verification_status != 'VERIFIED':
            raise Stop('NOT_VERIFIED: SBX Image identity is not verified')


@dataclass(frozen=True, slots=True)
class SbxAssembledImageIdentity:
    sandbox_id: str
    assembled_image_reference: str
    observed_assembled_image_digest: str
    observed_kit_references: tuple[str, ...]
    evidence_source: str
    verification_status: str


_SBX_TEMPLATE_EVIDENCE_SOURCE = (
    'sbx template ls --all --digests --no-trunc --json'
)
_SBX_INSPECT_EVIDENCE_SOURCE = 'sbx inspect --json'
_SBX_DIGEST = re.compile(r'sha256:[0-9a-f]{64}\Z')
_SBX_TAG = re.compile(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}\Z')
_SBX_TEMPLATE_FIELDS = {
    'id', 'repository', 'tag', 'digest', 'flavor', 'created_at', 'size',
}


def _unique_sbx_json_object(
    pairs: list[tuple[str, object]],
) -> dict[str, object]:
    result: dict[str, object] = {}
    for key, value in pairs:
        if key in result:
            raise ValueError('duplicate SBX JSON object key')
        result[key] = value
    return result


def _split_sbx_image_reference(
    reference: object,
) -> tuple[str, str] | None:
    if not isinstance(reference, str) or '@' in reference:
        return None
    repository, separator, tag = reference.rpartition(':')
    if (
        not separator
        or not repository
        or reference.rfind(':') < reference.rfind('/')
        or _SBX_TAG.fullmatch(tag) is None
        or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}', repository) is None
    ):
        return None
    first_component = repository.split('/', 1)[0]
    if '/' not in repository:
        repository = 'docker.io/library/' + repository
    elif (
        first_component != 'localhost'
        and '.' not in first_component
        and ':' not in first_component
    ):
        repository = 'docker.io/' + repository
    return repository, tag


def parse_sbx_template_listing(output: str) -> tuple[SbxTemplateImage, ...]:
    try:
        listing = json.loads(output, object_pairs_hook=_unique_sbx_json_object)
    except (TypeError, ValueError) as exc:
        raise Stop('SBX_OUTPUT_INVALID: template listing is not valid JSON') from exc
    if not isinstance(listing, list):
        raise Stop('SBX_OUTPUT_INVALID: template listing must be a JSON array')

    templates: list[SbxTemplateImage] = []
    for record in listing:
        if not isinstance(record, dict) or not _SBX_TEMPLATE_FIELDS.issubset(record):
            raise Stop('SBX_IDENTITY_MISSING: Template record fields are incomplete')
        template_id = record['id']
        repository = record['repository']
        tag = record['tag']
        digest = record['digest']
        flavor = record['flavor']
        created_at = record['created_at']
        size = record['size']
        if (
            not isinstance(template_id, str)
            or not template_id
            or len(template_id) > 512
            or not isinstance(repository, str)
            or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}', repository) is None
            or not isinstance(tag, str)
            or (tag and _SBX_TAG.fullmatch(tag) is None)
            or not isinstance(digest, str)
            or _SBX_DIGEST.fullmatch(digest) is None
            or not isinstance(flavor, str)
            or not flavor
            or len(flavor) > 64
            or not isinstance(created_at, str)
            or len(created_at) > 64
            or isinstance(size, bool)
            or not isinstance(size, int)
            or size < 0
        ):
            raise Stop('SBX_IDENTITY_MISSING: Template record identity is invalid')
        try:
            timestamp = datetime.fromisoformat(created_at.replace('Z', '+00:00'))
        except ValueError as exc:
            raise Stop('SBX_IDENTITY_MISSING: Template creation time is invalid') from exc
        if timestamp.tzinfo is None or timestamp.utcoffset() is None:
            raise Stop('SBX_IDENTITY_MISSING: Template creation time has no timezone')
        templates.append(SbxTemplateImage(
            template_id, repository, tag, digest, flavor, created_at, size,
        ))
    return tuple(templates)


def _load_sbx_template_listing(runner: Runner) -> tuple[SbxTemplateImage, ...]:
    returncode, output, error = runner.sbx_detailed_result(
        '--no-input', 'template', 'ls', '--all', '--digests', '--no-trunc', '--json',
    )
    if returncode != 0:
        _raise_sbx_image_command_error(returncode, output, error)
    return parse_sbx_template_listing(output)


def _find_sbx_template(
    templates: tuple[SbxTemplateImage, ...],
    repository: str,
    tag: str,
) -> SbxTemplateImage:
    matches = [
        template for template in templates
        if template.repository == repository and template.tag == tag
    ]
    if not matches:
        if tag and any(
            template.repository == repository and template.tag == ''
            for template in templates
        ):
            raise Stop(
                f'SBX_IMAGE_NOT_FOUND: {repository}:{tag} is absent; '
                'an untagged Template is not equivalent',
            )
        raise Stop(f'SBX_IMAGE_NOT_FOUND: no exact Template for {repository}:{tag}')
    if len(matches) != 1:
        raise Stop(
            f'SBX_IDENTITY_AMBIGUOUS: multiple Templates match {repository}:{tag}',
        )
    return matches[0]


def _raise_sbx_image_command_error(returncode: int, stdout: str, stderr: str) -> None:
    output = f'{stderr}\n{stdout}'.casefold()
    if any(marker in output for marker in (
        'not signed in to docker', 'authentication required', 'unauthorized',
        'unauthenticated', 'no basic auth credentials', 'access denied',
    )):
        raise Stop('SBX_AUTH_REQUIRED: Docker Sandboxes authentication is required')
    if any(marker in output for marker in (
        'template image not found', 'no such template', 'image not found',
        'not found in template store',
    )):
        raise Stop('SBX_IMAGE_NOT_FOUND: requested workload is absent from the SBX store')
    if any(marker in output for marker in (
        'unknown flag', 'unknown command', 'flag provided but not defined',
    )):
        raise Stop('SBX_CLI_UNSUPPORTED: installed CLI lacks required identity options')
    raise Stop(
        f'SBX_CLI_UNSUPPORTED: SBX identity query failed with exit {returncode}',
    )


def resolve_sbx_native_workload_image_identity(
    runner: Runner,
    requested_kit_reference: str = SHELL_WORKLOAD,
) -> SbxNativeImageIdentity:
    if requested_kit_reference != SHELL_WORKLOAD:
        raise Stop('SBX_IDENTITY_MISMATCH: requested workload tag is unexpected')
    parsed = _split_sbx_image_reference(requested_kit_reference)
    if parsed is None:
        raise Stop('SBX_IDENTITY_MISMATCH: requested Kit reference is malformed')
    repository, tag = parsed
    template = _find_sbx_template(
        _load_sbx_template_listing(runner), repository, tag,
    )
    if template.flavor != 'shell':
        raise Stop('SBX_IDENTITY_MISMATCH: requested Kit flavor is not shell')
    return SbxNativeImageIdentity(
        requested_kit_reference=requested_kit_reference,
        resolved_kit_digest=template.digest,
        create_image_reference=template.repository + '@' + template.digest,
        template_id=template.template_id,
        evidence_source=_SBX_TEMPLATE_EVIDENCE_SOURCE,
        verification_status='VERIFIED',
    )


def verify_sbx_native_sandbox_image_identity(
    runner: Runner,
    sandbox: str,
    expected: SbxNativeImageIdentity,
    expected_sandbox_id: str,
) -> SbxAssembledImageIdentity:
    if (not isinstance(expected_sandbox_id, str)
            or re.fullmatch(
                r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}',
                expected_sandbox_id,
            ) is None):
        raise Stop('SBX_IDENTITY_MISSING: expected Sandbox ID is invalid')
    returncode, output, error = runner.sbx_detailed_result(
        '--no-input', 'inspect', sandbox, '--json',
    )
    if returncode != 0:
        _raise_sbx_image_command_error(returncode, output, error)
    try:
        inspected = json.loads(output, object_pairs_hook=_unique_sbx_json_object)
    except (TypeError, ValueError) as exc:
        raise Stop('SBX_OUTPUT_INVALID: Sandbox inspect output is not valid JSON') from exc
    if not isinstance(inspected, dict) or not {
        'id', 'image', 'image_digest', 'kits',
    }.issubset(inspected):
        raise Stop('SBX_IDENTITY_MISSING: Sandbox inspect fields are incomplete')
    sandbox_id = inspected['id']
    image_reference = inspected['image']
    image_digest = inspected['image_digest']
    kit_references = inspected['kits']
    if not isinstance(sandbox_id, str) or sandbox_id != expected_sandbox_id:
        raise Stop('SBX_IDENTITY_MISMATCH: Sandbox or assembled Image identity differs')
    if not isinstance(image_digest, str) or _SBX_DIGEST.fullmatch(image_digest) is None:
        raise Stop('SBX_IDENTITY_MISSING: assembled Image digest is missing or invalid')
    parsed_image = _split_sbx_image_reference(image_reference)
    if parsed_image is None:
        raise Stop('SBX_IDENTITY_MISSING: assembled Image reference is invalid')
    if (
        not isinstance(kit_references, list)
        or not 1 <= len(kit_references) <= 128
        or any(
            not isinstance(reference, str)
            or not reference
            or len(reference) > 512
            for reference in kit_references
        )
    ):
        raise Stop('SBX_IDENTITY_MISSING: Sandbox Kit references are incomplete')
    requested_parts = _split_sbx_image_reference(expected.requested_kit_reference)
    assert requested_parts is not None
    requested_count = sum(
        reference == expected.requested_kit_reference
        for reference in kit_references
    )
    if (
        requested_count != 1
        or any(
            reference.startswith(requested_parts[0] + ':')
            and reference != expected.requested_kit_reference
            for reference in kit_references
        )
    ):
        raise Stop('SBX_IDENTITY_MISMATCH: Sandbox Kit references contradict Create binding')

    if parsed_image == requested_parts:
        raise Stop('SBX_IDENTITY_MISMATCH: assembled Image aliases the requested Kit')
    templates = _load_sbx_template_listing(runner)
    kit_template = _find_sbx_template(templates, *requested_parts)
    if (
        kit_template.digest != expected.resolved_kit_digest
        or expected.create_image_reference
        != kit_template.repository + '@' + kit_template.digest
    ):
        raise Stop('SBX_IDENTITY_MISMATCH: Kit Template digest changed after Create')
    assembled = _find_sbx_template(templates, *parsed_image)
    if assembled.digest != image_digest:
        raise Stop('SBX_IDENTITY_MISMATCH: assembled Image digest differs from Template')
    return SbxAssembledImageIdentity(
        sandbox_id=sandbox_id,
        assembled_image_reference=image_reference,
        observed_assembled_image_digest=image_digest,
        observed_kit_references=tuple(kit_references),
        evidence_source=f'{_SBX_INSPECT_EVIDENCE_SOURCE}; {_SBX_TEMPLATE_EVIDENCE_SOURCE}',
        verification_status='VERIFIED',
    )


def _session_matches_sbx_image_identity(session: Session, identity: SbxNativeImageIdentity) -> bool:
    return (
        session.has_verified_sbx_image_identity
        and session.create_image_reference == identity.create_image_reference
        and session.requested_kit_reference == identity.requested_kit_reference
        and session.resolved_kit_digest == identity.resolved_kit_digest
        and session.observed_sandbox_id == session.sandbox_id
        and session.image_verification_status == 'VERIFIED'
    )


def _session_matches_sbx_assembled_image_identity(
    session: Session,
    identity: SbxAssembledImageIdentity,
) -> bool:
    return (
        session.has_verified_sbx_image_identity
        and session.sandbox_id == identity.sandbox_id
        and session.observed_sandbox_id == identity.sandbox_id
        and session.assembled_image_reference == identity.assembled_image_reference
        and session.observed_assembled_image_digest
        == identity.observed_assembled_image_digest
        and session.observed_kit_references == identity.observed_kit_references
        and session.image_verification_status == identity.verification_status
    )


def _session_sbx_image_identity(session: Session) -> SbxNativeImageIdentity:
    if not session.has_verified_sbx_image_identity:
        raise Stop(
            'SBX_IDENTITY_MISSING: Session v3 has no verified SBX-native Image evidence',
        )
    if (session.requested_kit_reference is None
            or session.resolved_kit_digest is None
            or session.create_image_reference is None
            or session.image_evidence_source is None
            or session.image_verification_status is None):
        raise Stop(
            'SBX_IDENTITY_MISSING: Session v3 has incomplete SBX-native Image evidence',
        )
    return SbxNativeImageIdentity(
        requested_kit_reference=session.requested_kit_reference,
        resolved_kit_digest=session.resolved_kit_digest,
        create_image_reference=session.create_image_reference,
        template_id=None,
        evidence_source=session.image_evidence_source,
        verification_status=session.image_verification_status,
    )


def workspace_transfer_profile(workspace: pathlib.Path) -> str | None:
    try:
        origin = subprocess.run(
            ['git', '-C', str(workspace), 'remote', 'get-url', 'origin'],
            capture_output=True, text=True, check=False, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    if origin.returncode != 0:
        return None
    approved_origins = (
        r'git@github\.com:yohi/dotfiles-ai(?:\.git)?',
        r'ssh://git@github\.com/yohi/dotfiles-ai(?:\.git)?',
        r'https://github\.com/yohi/dotfiles-ai(?:\.git)?',
    )
    if any(re.fullmatch(pattern, origin.stdout.strip()) for pattern in approved_origins):
        return 'dotfiles-ai/workspace-safe-transfer/r2'
    return None


def export_v2_config(
    repo: pathlib.Path,
    output: pathlib.Path,
    *,
    verification_only: bool = False,
) -> pathlib.Path:
    script = HERE / 'prepare_opencode_v2.py'
    try:
        command = [sys.executable, str(script), '--repo-root', str(repo), '--out', str(output)]
        if verification_only:
            command.append('--verification-only')
        result = subprocess.run(
            command,
            check=False, capture_output=True, text=True, timeout=40,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Stop('APM V2 config generation could not complete') from exc
    if result.returncode != 0:
        raise Stop('APM V2 config generation failed')
    from sandbox.scripts.stage_opencode_v2 import StageError, verify_bundle

    try:
        verify_bundle(output, trusted_root=output.parent)
    except StageError as exc:
        raise Stop('APM V2 config bundle failed verification') from exc
    config = output / 'opencode.jsonc'
    if config.is_symlink() or not config.is_file():
        raise Stop('generated V2 config is missing or unsafe')
    return config


def is_compatible_sandbox(
    runner: Runner,
    name: str,
    expected_id: str | None = None,
) -> bool:
    # sbx ls --format json on v0.49.2 gives identity but does not report
    # workspace/mounts. Inspect the exact named sandbox before trusting it.
    import json

    raw = runner.sbx('ls', '-q', capture=True)
    names = {line.strip() for line in raw.splitlines() if line.strip()}
    if name not in names:
        return False

    try:
        listing = json.loads(runner.sbx('ls', '--format', 'json', capture=True))
    except (TypeError, ValueError) as exc:
        raise Stop('could not parse existing Sandbox identity') from exc
    records: list[object] | None
    if isinstance(listing, list):
        records = listing
    elif isinstance(listing, dict):
        candidate = listing.get('sandboxes')
        records = candidate if isinstance(candidate, list) else None
    else:
        records = None
    if not isinstance(records, list):
        raise Stop('could not establish existing Sandbox identity')
    matches = [row for row in records if isinstance(row, dict)
               and row.get('name') == name]
    if len(matches) != 1:
        raise Stop('could not establish existing Sandbox identity')
    row = matches[0]
    if expected_id is not None:
        actual_id = row.get('id')
        if not isinstance(actual_id, str) or actual_id != expected_id:
            raise Stop('Sandbox identity mismatch; refusing reuse')
    if row.get('agent') not in ('shell', 'sbx-kit-shell'):
        raise Stop('existing Sandbox agent is not shell')

    # Earlier CLI versions included optional workspace fields in the list.
    # If present and populated, they independently prohibit reuse.
    for field in ('workspace', 'workspaces'):
        if field in row and row[field] not in (None, '', '-', [], {}):
            raise Stop('existing Sandbox has a workspace mount; refusing reuse')

    try:
        detail = json.loads(runner.sbx('inspect', name, '--json', capture=True))
    except (TypeError, ValueError) as exc:
        raise Stop('could not parse Sandbox mount inspection') from exc
    if not isinstance(detail, dict) or detail.get('name') != name:
        raise Stop('Sandbox inspection identity mismatch; refusing reuse')
    mounts = detail.get('runtime_mounts')
    if not isinstance(mounts, list):
        raise Stop('Sandbox mount information missing or invalid; refusing reuse')
    if mounts:
        raise Stop('existing Sandbox has runtime mounts; refusing reuse')
    return True


def verified_sandbox_id(runner: Runner, name: str) -> str:
    """Return an observed ID only after exact identity and mountless checks pass."""
    import json

    try:
        listing = json.loads(runner.sbx('ls', '--format', 'json', capture=True))
    except (TypeError, ValueError) as exc:
        raise Stop('could not parse existing Sandbox identity') from exc
    records = listing if isinstance(listing, list) else (
        listing.get('sandboxes') if isinstance(listing, dict) else None
    )
    if not isinstance(records, list):
        raise Stop('could not establish existing Sandbox identity')
    matches = [row for row in records if isinstance(row, dict) and row.get('name') == name]
    if len(matches) != 1:
        raise Stop('could not establish existing Sandbox identity')
    sandbox_id = matches[0].get('id')
    if (not isinstance(sandbox_id, str)
            or re.fullmatch(
                r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}',
                sandbox_id,
            ) is None):
        raise Stop('Sandbox identity is missing or malformed')
    if not is_compatible_sandbox(runner, name, sandbox_id):
        raise Stop('Sandbox identity or mountless verification failed')
    return sandbox_id


def export_config(repo: pathlib.Path, out: pathlib.Path) -> tuple[pathlib.Path, str]:
    """Reuse existing SSOT exporter and verifier rather than copying v1 config."""
    from sandbox.scripts.stage_opencode_v2 import verify_bundle

    cmd = [sys.executable, str(HERE / 'prepare_opencode_v2.py'),
           '--repo-root', str(repo), '--out', str(out)]
    result = subprocess.run(cmd, capture_output=True, text=True, timeout=40)
    if result.returncode:
        raise Stop('apm.yml configuration export failed; existing settings untouched')
    digest = verify_bundle(out, trusted_root=out.parent)
    # Source export is scalar-only; files are explicitly safe for a different
    # UID to read. A dedicated temp directory is used, not the repo itself.
    out.chmod(0o755)
    for item in out.iterdir():
        if item.is_symlink() or not item.is_file():
            raise Stop('export contains non-regular files')
        item.chmod(0o644)
    return out, digest


def execute(runner: Runner, name: str, *args: str) -> None:
    runner.sbx('exec', name, *args)


def _set_acl(paths: tuple[pathlib.Path, ...], *options: str) -> None:
    setfacl = shutil.which('setfacl')
    if setfacl is None:
        raise Stop('setfacl is required for private Workspace staging')
    for offset in range(0, len(paths), 64):
        batch = paths[offset:offset + 64]
        try:
            result = subprocess.run(
                [setfacl, *options, '--', *(str(path) for path in batch)],
                check=False, capture_output=True, text=True, timeout=15,
            )
        except (OSError, subprocess.TimeoutExpired) as exc:
            raise Stop('could not set private Workspace ACL') from exc
        if result.returncode != 0:
            raise Stop('could not set private Workspace ACL')


def grant_snapshot_access(snapshot: pathlib.Path, operator: str) -> None:
    if operator == getpass.getuser():
        return
    if re.fullmatch(r'[a-z_][a-z0-9_-]*', operator) is None:
        raise Stop('invalid Sandbox operator user')
    _set_acl((snapshot,), '-R', '-m', f'u:{operator}:r--')
    directories = [snapshot]

    def fail_walk(error: OSError) -> None:
        raise Stop('could not inspect private Workspace staging') from error

    for current, children, _ in os.walk(snapshot, followlinks=False, onerror=fail_walk):
        for name in children:
            child = pathlib.Path(current) / name
            if child.is_symlink():
                raise Stop('Workspace staging unexpectedly contains a symlink')
            directories.append(child)
    for offset in range(0, len(directories), 64):
        _set_acl(tuple(directories[offset:offset + 64]), '-m', f'u:{operator}:r-x')


def grant_collection_directory_access(directory: pathlib.Path, operator: str) -> None:
    if operator == getpass.getuser():
        return
    if re.fullmatch(r'[a-z_][a-z0-9_-]*', operator) is None:
        raise Stop('invalid Sandbox operator user')
    _set_acl((directory,), '-m', f'u:{operator}:rwx')


def grant_collected_workspace_access(incoming: pathlib.Path, operator: str,
                                    host_user: str) -> None:
    if operator == host_user:
        return
    if re.fullmatch(r'[a-z_][a-z0-9_-]*', host_user) is None:
        raise Stop('invalid Host user for collection ACL')
    setfacl = shutil.which('setfacl')
    find = shutil.which('find')
    if setfacl is None or find is None:
        raise Stop('setfacl and find are required for private change collection')
    run_operator(operator, setfacl, '-m', f'u:{host_user}:r-x', '--', str(incoming))
    run_operator(
        operator, find, str(incoming), '-type', 'd', '-exec', setfacl, '-m',
        f'u:{host_user}:r-x', '--', '{}', '+',
    )
    run_operator(
        operator, find, str(incoming), '-type', 'f', '-exec', setfacl, '-m',
        f'u:{host_user}:r--', '--', '{}', '+',
    )


def transfer_workspace(runner: Runner, name: str, snapshot: pathlib.Path,
                       manifest: WorkspaceManifest, operator: str) -> str:
    oc2_workspace = importlib.import_module('oc2_workspace')

    if not isinstance(manifest, oc2_workspace.Manifest):
        raise Stop('invalid workspace manifest')
    parent = f'{ROOT}/projects'
    destination = parent + '/' + secrets.token_hex(16)
    execute(runner, name, 'mkdir', '-p', parent)
    status = runner.destination_status(name, destination)
    if status in (10, 12):
        raise Stop('DESTINATION_EXISTS')
    if status == 11:
        raise Stop('DESTINATION_CHECK_INDETERMINATE')
    if status != 0:
        raise Stop('DESTINATION_CHECK_COMMAND_FAILED')
    checked = snapshot.parent / (snapshot.name + '-verified')
    oc2_workspace.materialize(pathlib.Path(manifest.root), checked, manifest, for_guest=True)
    if snapshot.exists():
        shutil.rmtree(snapshot)
    checked.rename(snapshot)
    grant_snapshot_access(snapshot, operator)
    runner.sbx('cp', str(snapshot), f'{name}:{destination}')
    execute(runner, name, 'chmod', '-R', 'u+rwX', destination)
    for entry in manifest.files:
        remote_file = destination + '/' + entry.path
        result = runner.sbx('exec', name, 'sha256sum', remote_file, capture=True).split()
        if not result or result[0] != entry.sha256:
            raise Stop('workspace transfer checksum mismatch')
    return destination


def _transfer_verified_file(
    runner: Runner,
    name: str,
    transfer: VerifiedFileTransfer,
) -> None:
    """Copy or reuse one Guest file only after matching its expected SHA-256."""
    status = runner.destination_status(name, transfer.destination)
    if status == 0:
        runner.sbx('cp', str(transfer.source), f'{name}:{transfer.destination}')
    elif status == 10:
        pass
    elif status == 12:
        raise Stop(transfer.unsafe_message)
    else:
        raise Stop(transfer.unknown_status_message)
    output = runner.sbx(
        'exec', name, 'sha256sum', transfer.destination, capture=True,
    ).split()
    if not output or output[0] != transfer.sha256:
        raise Stop(transfer.mismatch_message)


def stage(runner: Runner, name: str, bundle: pathlib.Path, manifest_sha: str,
          guest_script: pathlib.Path, assets_file: pathlib.Path | None = None,
          assets_sha: str | None = None,
          phase4_plugin_file: pathlib.Path | None = None,
          phase4_plugins_sha: str | None = None, *,
          superpowers_source: pathlib.Path | None = None) -> None:
    if (phase4_plugin_file is None) != (phase4_plugins_sha is None):
        raise Stop('Phase 4 plugin asset file and hash must be supplied together')
    if phase4_plugin_file is not None and phase4_plugins_sha is not None:
        if (phase4_plugin_file.is_symlink() or not phase4_plugin_file.is_file()
                or phase4_plugin_file.stat().st_size > 512 * 1024):
            raise Stop('Phase 4 plugin asset must be a regular file within the size limit')
        current = phase4_plugin_file.absolute()
        while current != current.parent:
            if current.is_symlink():
                raise Stop('Phase 4 plugin asset path contains a symlink')
            current = current.parent
        if re.fullmatch(r'[0-9a-f]{64}', phase4_plugins_sha) is None:
            raise Stop('invalid Phase 4 plugin asset hash')
        if hashlib.sha256(phase4_plugin_file.read_bytes()).hexdigest() != phase4_plugins_sha:
            raise Stop('Phase 4 plugin asset local SHA mismatch')
    destination = f'{ROOT}/bundles/{manifest_sha[:16]}'
    script_sha = hashlib.sha256(guest_script.read_bytes()).hexdigest()
    native_helper = HERE / 'oc2_agent_native.py'
    native_helper_sha = hashlib.sha256(native_helper.read_bytes()).hexdigest()
    identity_helper = HERE / 'oc2_identity.py'
    identity_helper_sha = hashlib.sha256(identity_helper.read_bytes()).hexdigest()
    phase4_policy = HERE / 'oc2_phase4_policy.py' if phase4_plugin_file is not None else None
    phase4_policy_sha = (
        hashlib.sha256(phase4_policy.read_bytes()).hexdigest()
        if phase4_policy is not None else None
    )
    verifier_dir = (
        f'{ROOT}/scripts/oc2_guest_{script_sha[:16]}_{native_helper_sha[:16]}_'
        f'{identity_helper_sha[:16]}'
    )
    if phase4_policy_sha is not None:
        verifier_dir += '_phase4_' + phase4_policy_sha[:16]
    script_dest = f'{verifier_dir}/oc2_guest.py'
    native_helper_dest = f'{verifier_dir}/oc2_agent_native.py'
    identity_helper_dest = f'{verifier_dir}/oc2_identity.py'
    superpowers_destination: str | None = None
    superpowers_parent: str | None = None
    if superpowers_source is not None:
        from oc2_agent_native import SUPERPOWERS_TREE_PATH

        if superpowers_source.is_symlink() or not superpowers_source.is_dir():
            raise Stop('verified Superpowers source directory is missing or linked')
        superpowers_destination = f'{ROOT}/{SUPERPOWERS_TREE_PATH}'
        superpowers_parent = str(pathlib.PurePosixPath(superpowers_destination).parent)
    # sbx exec v0.49.2 was observed invoking bash -c without the expected
    # trailing positional parameters. Use direct argv for filesystem operations.
    directories = [ROOT, f'{ROOT}/bundles', f'{ROOT}/scripts', verifier_dir]
    if superpowers_parent is not None:
        directories.append(superpowers_parent)
    execute(runner, name, 'mkdir', '-p', *directories)
    execute(runner, name, 'chmod', '700', *directories)
    # Never overwrite an existing bundle or bootstrap script. Reuse is allowed
    # only after the guest validates their content and hash.
    status = runner.destination_status(name, destination)
    if status == 0:
        runner.sbx('cp', str(bundle), f'{name}:{destination}')
    elif status == 13:
        # Existing directory; downstream Guest verification remains mandatory.
        pass
    elif status in (10, 12):
        raise Stop('unsafe remote bundle destination')
    else:
        raise Stop('cannot determine remote bundle state')
    for transfer in (
        VerifiedFileTransfer(guest_script, script_dest, script_sha,
                             'unsafe guest asset verifier path',
                             'cannot determine remote bootstrap script state',
                             'guest bootstrap code SHA mismatch'),
        VerifiedFileTransfer(native_helper, native_helper_dest, native_helper_sha,
                             'unsafe guest native verifier path',
                             'cannot determine remote native verifier state',
                             'guest native verifier SHA mismatch'),
        VerifiedFileTransfer(identity_helper, identity_helper_dest, identity_helper_sha,
                             'unsafe guest identity verifier path',
                             'cannot determine guest identity verifier state',
                             'guest identity verifier SHA mismatch'),
    ):
        _transfer_verified_file(runner, name, transfer)
    phase4_policy_dest: str | None = None
    if phase4_policy is not None and phase4_policy_sha is not None:
        phase4_policy_dest = f'{verifier_dir}/oc2_phase4_policy.py'
        _transfer_verified_file(
            runner, name,
            VerifiedFileTransfer(phase4_policy, phase4_policy_dest, phase4_policy_sha,
                                 'unsafe guest Phase 4 policy path',
                                 'cannot determine guest Phase 4 policy state',
                                 'guest Phase 4 policy SHA mismatch'),
        )
    if superpowers_source is not None and superpowers_destination is not None:
        source_status = runner.directory_status(name, superpowers_destination)
        if source_status == 0:
            runner.sbx('cp', str(superpowers_source), f'{name}:{superpowers_destination}')
        elif source_status == 10:
            pass
        elif source_status == 12:
            raise Stop('unsafe guest Superpowers source path')
        else:
            raise Stop('cannot determine guest Superpowers source state')
    args = ['--bundle', destination, '--expected-sha', manifest_sha]
    if (assets_file is None) != (assets_sha is None):
        raise Stop('asset file and hash must be supplied together')
    if assets_file is not None and assets_sha is not None:
        if re.fullmatch(r'[0-9a-f]{64}', assets_sha) is None:
            raise Stop('invalid asset hash')
        remote_assets = f'{ROOT}/assets/{assets_sha[:16]}.json'
        execute(runner, name, 'mkdir', '-p', f'{ROOT}/assets')
        _transfer_verified_file(
            runner, name,
            VerifiedFileTransfer(
                assets_file, remote_assets, assets_sha,
                'unsafe guest asset bundle path',
                'cannot establish guest asset state',
                'guest asset bundle SHA mismatch',
            ),
        )
        args.extend(['--assets', remote_assets, '--expected-assets-sha', assets_sha])
    if phase4_plugin_file is not None and phase4_plugins_sha is not None:
        remote_phase4 = f'{ROOT}/assets/phase4-{phase4_plugins_sha[:16]}.json'
        status = runner.destination_status(name, remote_phase4)
        if status == 0:
            runner.sbx('cp', str(phase4_plugin_file), f'{name}:{remote_phase4}')
        elif status == 10:
            pass
        elif status == 12:
            raise Stop('unsafe Phase 4 plugin asset path')
        else:
            raise Stop('cannot establish Phase 4 plugin asset state')
        phase4_checksum = runner.sbx(
            'exec', name, 'sha256sum', remote_phase4, capture=True,
        ).split()
        if not phase4_checksum or phase4_checksum[0] != phase4_plugins_sha:
            raise Stop('Phase 4 plugin asset SHA mismatch')
        args.extend([
            '--phase4-plugin-assets', remote_phase4,
            '--expected-phase4-plugin-sha', phase4_plugins_sha,
        ])
    execute(runner, name, 'python3', script_dest, *args)


def prepare_verification_runtime(
    repo: pathlib.Path,
    sandbox: str,
    plugin_dir: pathlib.Path,
) -> str:
    runner = Runner(getpass.getuser())
    if not is_compatible_sandbox(runner, sandbox):
        raise Stop('verification mode requires an existing compatible mountless Sandbox')
    if cli_path(runner, sandbox) is None:
        raise Stop('verification mode requires the pinned OpenCode CLI to be present')
    from sandbox.scripts.stage_opencode_v2 import verify_bundle

    with tempfile.TemporaryDirectory(prefix='oc2-plugin-mcp-') as temporary:
        temporary_path = pathlib.Path(temporary)
        bundle = temporary_path / 'bundle'
        export_v2_config(repo, bundle, verification_only=True)
        config_sha = verify_bundle(bundle, trusted_root=bundle.parent)
        from oc2_assets import (
            AssetError,
            build as build_assets,
            export_superpowers_tree,
            write_new,
        )

        try:
            asset_raw, asset_sha = build_assets(
                repo, verification_only=True, plugin_dir=plugin_dir,
            )
            superpowers_source = temporary_path / 'verification-superpowers'
            export_superpowers_tree(repo, plugin_dir, superpowers_source)
        except AssetError as exc:
            raise Stop('verification Plugin/MCP asset export failed: ' + str(exc)) from exc
        asset_file = temporary_path / 'assets.json'
        write_new(asset_file, asset_raw)
        generator_fingerprint = verification_generator_fingerprint(
            HERE / 'oc2_guest.py', HERE / 'oc2_agent_native.py', HERE / 'oc2_identity.py',
        )
        runtime_sha: str = runtime_identity_sha256(
            config_sha, asset_sha, generator_fingerprint,
        )
        runtime_destination = f'{ROOT}/runtime/{runtime_sha[:16]}'
        destination_status = runner.destination_status(sandbox, runtime_destination)
        if destination_status == 10:
            raise Stop('verification Runtime identity already exists; refusing reuse')
        if destination_status == 12:
            raise Stop('verification Runtime destination is unsafe')
        if destination_status != 0:
            raise Stop('could not establish verification Runtime identity availability')
        stage(
            runner, sandbox, bundle, config_sha, HERE / 'oc2_guest.py',
            asset_file, asset_sha, superpowers_source=superpowers_source,
        )
        print('OC2_VERIFICATION_PREPARED: sandbox=' + sandbox + ' runtime=' + runtime_sha[:16])
        return str(runtime_sha)


def prepare_phase4_runtime(
    repo: pathlib.Path,
    request: Phase4RuntimeRequest,
) -> str:
    """Stage a fresh Phase 4 Runtime in a dedicated, existing Sandbox."""
    if (not NAME_RE.fullmatch(request.sandbox)
            or not request.sandbox.startswith('oc2-phase4-')):
        raise Stop('Phase 4 requires a new dedicated oc2-phase4-* Sandbox')
    runner = Runner(getpass.getuser())
    if not is_compatible_sandbox(runner, request.sandbox):
        raise Stop('Phase 4 requires an existing compatible mountless Sandbox')
    if cli_path(runner, request.sandbox) is None:
        raise Stop('Phase 4 requires the pinned OpenCode CLI to be present')
    from sandbox.scripts.stage_opencode_v2 import verify_bundle
    from oc2_assets import (
        AssetError,
        build as build_assets,
        build_phase4_plugins,
        export_superpowers_tree,
        write_new,
    )

    with tempfile.TemporaryDirectory(prefix='oc2-phase4-plugins-') as temporary:
        temporary_path = pathlib.Path(temporary)
        bundle = temporary_path / 'bundle'
        export_v2_config(repo, bundle, verification_only=True)
        config_sha = verify_bundle(bundle, trusted_root=bundle.parent)
        try:
            base_assets_raw, base_assets_sha = build_assets(
                repo,
                verification_only=True,
                plugin_dir=request.superpowers_plugin_dir,
            )
            superpowers_source = temporary_path / 'verification-superpowers'
            export_superpowers_tree(
                repo, request.superpowers_plugin_dir, superpowers_source,
            )
            phase4_assets_raw, phase4_assets_sha = build_phase4_plugins(
                repo,
                (request.artifacts.akane, request.artifacts.sibyl),
                explicit_opt_in=True,
            )
        except AssetError as exc:
            raise Stop('Phase 4 asset export failed: ' + str(exc)) from exc
        base_assets_file = temporary_path / 'base-assets.json'
        phase4_assets_file = temporary_path / 'phase4-plugin-assets.json'
        write_new(base_assets_file, base_assets_raw)
        write_new(phase4_assets_file, phase4_assets_raw)

        generator_fingerprint = phase4_generator_fingerprint((
            HERE / 'oc2_guest.py',
            HERE / 'oc2_agent_native.py',
            HERE / 'oc2_identity.py',
            HERE / 'oc2_phase4_policy.py',
        ))
        runtime_sha = phase4_runtime_identity_sha256(Phase4RuntimeIdentity(
            config_sha,
            base_assets_sha,
            phase4_assets_sha,
            generator_fingerprint,
        ))
        destination = f'{ROOT}/runtime/{runtime_sha[:16]}'
        destination_status = runner.destination_status(request.sandbox, destination)
        if destination_status == 10:
            raise Stop('Phase 4 Runtime identity already exists; refusing reuse')
        if destination_status == 12:
            raise Stop('Phase 4 Runtime destination is unsafe')
        if destination_status != 0:
            raise Stop('could not establish Phase 4 Runtime identity availability')

        stage(
            runner,
            request.sandbox,
            bundle,
            config_sha,
            HERE / 'oc2_guest.py',
            base_assets_file,
            base_assets_sha,
            superpowers_source=superpowers_source,
            phase4_plugin_file=phase4_assets_file,
            phase4_plugins_sha=phase4_assets_sha,
        )
        print('OC2_PHASE4_PREPARED: sandbox=' + request.sandbox + ' runtime=' + runtime_sha[:16])
        return str(runtime_sha)


def cli_path(runner: Runner, name: str) -> str | None:
    for candidate in PINNED:
        result = runner.sbx(
            'exec', name, 'sh', '-c',
            'if test -x "$1"; then "$1" --version; fi',
            'oc2-version-probe', candidate, capture=True,
        ).strip()
        if result in (VERSION, 'v' + VERSION, 'opencode v' + VERSION):
            return candidate
    return None


def provision_cli(runner: Runner, name: str) -> str:
    found = cli_path(runner, name)
    if found is None:
        raise Stop('pinned OpenCode CLI is not present in the Sandbox kit')
    return found


def provision_host_broker_cli(runner: Runner, name: str, binary: pathlib.Path) -> str:
    expected_sha = _sha256_verified_cli(binary)
    for directory in ('/opt/oc2', '/opt/oc2/bin'):
        if runner.directory_status(name, directory) != 0:
            raise Stop('fixed OpenCode CLI parent directory is not absent')
        execute(runner, name, 'mkdir', '-m', '0700', directory)
        if runner.directory_status(name, directory) != 10:
            raise Stop('fixed OpenCode CLI parent directory is unsafe')

    destination = PINNED[0]
    if runner.destination_status(name, destination) != 0:
        raise Stop('fixed OpenCode CLI destination is not absent')
    _transfer_verified_file(
        runner,
        name,
        VerifiedFileTransfer(
            source=binary,
            destination=destination,
            sha256=expected_sha,
            unsafe_message='fixed OpenCode CLI destination is unsafe',
            unknown_status_message='fixed OpenCode CLI destination status is unknown',
            mismatch_message='fixed OpenCode CLI transfer checksum mismatch',
        ),
    )
    if runner.destination_status(name, destination) != 10:
        raise Stop('fixed OpenCode CLI Guest file is not regular')
    runner.sbx('exec', name, 'chmod', '0700', destination)
    runner.sbx(
        'exec', name, 'python3', '-I', '-c',
        CLI_FILE_METADATA_CHECK_SCRIPT, destination,
    )
    return provision_cli(runner, name)


GUEST_EXEC_WRAPPER = r'''import os
import re
import sys
from urllib.parse import urlsplit

PROXY_NAMES = ('HTTP_PROXY', 'HTTPS_PROXY', 'NO_PROXY')


def stop(message):
    print('OC2_PROXY_STOP: ' + message, file=sys.stderr)
    raise SystemExit(125)


arguments = sys.argv[2:]
try:
    separator = arguments.index('--')
except ValueError:
    stop('invalid runtime wrapper arguments')
runtime_entries = arguments[:separator]
target = arguments[separator + 1:]
if not target:
    stop('missing target process')

child_environment = {}
for entry in runtime_entries:
    key, delimiter, value = entry.partition('=')
    if (not delimiter or re.fullmatch(r'[A-Za-z_][A-Za-z0-9_]*', key) is None
            or key in child_environment or key.upper() in PROXY_NAMES):
        stop('invalid fixed runtime environment')
    child_environment[key] = value

broker_url = child_environment.pop('OC2_HOST_BROKER_URL', None)
broker_host = None
if broker_url is not None:
    try:
        parsed_broker = urlsplit(broker_url)
        broker_port = parsed_broker.port
    except ValueError:
        stop('unsafe Host Broker URL')
    if (parsed_broker.scheme != 'https'
            or parsed_broker.hostname not in ('host.docker.internal', '127.0.0.1')
            or broker_port is None or not 1 <= broker_port <= 65535
            or parsed_broker.username or parsed_broker.password
            or parsed_broker.path not in ('/v1', '/v1/')
            or parsed_broker.query or parsed_broker.fragment
            or re.search(r'[?#\s]', broker_url)):
        stop('unsafe Host Broker URL')
    broker_host = parsed_broker.hostname

proxy_environment = {}
for name in PROXY_NAMES:
    variants = [os.environ[key] for key in (name, name.lower()) if key in os.environ]
    if len(variants) == 2 and variants[0] != variants[1]:
        stop('conflicting proxy environment variables')
    if variants:
        proxy_environment[name] = variants[0]

if 'HTTPS_PROXY' not in proxy_environment:
    stop('required HTTPS proxy configuration is missing or unsafe')
for proxy in (proxy_environment[name] for name in ('HTTP_PROXY', 'HTTPS_PROXY')
              if name in proxy_environment):
    if any(ord(character) < 32 or ord(character) == 127 for character in proxy):
        stop('unsafe proxy URL')
    try:
        parsed = urlsplit(proxy)
        valid_proxy = (
            parsed.scheme in ('http', 'https')
            and bool(parsed.hostname)
            and parsed.username is None
            and parsed.password is None
            and parsed.path in ('', '/')
            and not parsed.query
            and not parsed.fragment
        )
        parsed.port
    except ValueError:
        stop('unsafe proxy URL')
    if not valid_proxy:
        stop('unsafe proxy URL')

bypasses = proxy_environment.get('NO_PROXY', '')
if bypasses:
    entries = [entry.strip().lower() for entry in bypasses.split(',')]
    allowed_no_proxy = (
        'localhost', '127.0.0.1', '::1', 'gateway.docker.internal',
    )
    if broker_host is not None:
        allowed_no_proxy = (*allowed_no_proxy, broker_host)
    if any(entry not in allowed_no_proxy for entry in entries):
        stop('unsafe NO_PROXY entries')
    proxy_environment['NO_PROXY'] = ','.join(entries)
if broker_host is not None and broker_host not in proxy_environment.get('NO_PROXY', '').split(','):
    bypasses = proxy_environment.get('NO_PROXY', '')
    proxy_environment['NO_PROXY'] = ','.join(filter(None, (bypasses, broker_host)))

child_environment.update(proxy_environment)
os.execvpe(target[0], target, child_environment)
'''


def launch(runner: Runner, request: SandboxLaunch,
           broker: HostBrokerLaunch | None = None) -> None:
    # Use sbx exec's native --workdir and direct argv instead of bash -c
    # positional parameters. The configured runtime is fully sandbox-local.
    if re.fullmatch(r'[0-9a-f]{64}', request.digest) is None:
        raise Stop('invalid runtime digest')
    if request.cli not in PINNED:
        raise Stop('unapproved OpenCode executable path')
    runtime = f'{ROOT}/runtime/{request.digest[:16]}'
    unified_runtime = request.bundle is not None
    if request.bundle is not None:
        if (request.manifest_sha is None or request.assets_file is None
                or request.assets_sha is None or request.phase4_plugin_file is None
                or request.phase4_plugins_sha is None
                or request.superpowers_source is None):
            raise Stop(
                'unified Runtime requires config, asset, and pinned Plugin identities/source'
            )
        stage(
            runner, request.name, request.bundle, request.manifest_sha,
            HERE / 'oc2_guest.py', request.assets_file, request.assets_sha,
            phase4_plugin_file=request.phase4_plugin_file,
            phase4_plugins_sha=request.phase4_plugins_sha,
            superpowers_source=request.superpowers_source,
        )
    elif any((request.manifest_sha, request.phase4_plugin_file, request.phase4_plugins_sha)):
        raise Stop('unified Runtime inputs must be supplied together')
    if (request.assets_file is None) != (request.assets_sha is None):
        raise Stop('asset file and hash must be supplied together')
    if (not unified_runtime and request.assets_file is not None
            and request.assets_sha is not None):
        if re.fullmatch(r'[0-9a-f]{64}', request.assets_sha) is None:
            raise Stop('invalid asset hash')
        remote_assets = f'{ROOT}/assets/{request.assets_sha[:16]}.json'
        guest_script = HERE / 'oc2_guest.py'
        guest_script_sha = hashlib.sha256(guest_script.read_bytes()).hexdigest()
        native_helper = HERE / 'oc2_agent_native.py'
        native_helper_sha = hashlib.sha256(native_helper.read_bytes()).hexdigest()
        identity_helper = HERE / 'oc2_identity.py'
        identity_helper_sha = hashlib.sha256(identity_helper.read_bytes()).hexdigest()
        verifier_dir = (
            f'{ROOT}/scripts/oc2_guest_{guest_script_sha[:16]}_{native_helper_sha[:16]}_'
            f'{identity_helper_sha[:16]}'
        )
        remote_script = f'{verifier_dir}/oc2_guest.py'
        remote_helper = f'{verifier_dir}/oc2_agent_native.py'
        remote_identity_helper = f'{verifier_dir}/oc2_identity.py'
        runner.sbx(
            'exec', request.name, 'mkdir', '-p',
            f'{ROOT}/assets', f'{ROOT}/scripts', verifier_dir,
        )
        for source, remote, expected_sha, label in (
            (request.assets_file, remote_assets, request.assets_sha, 'asset bundle'),
            (guest_script, remote_script, guest_script_sha, 'asset verifier'),
            (native_helper, remote_helper, native_helper_sha, 'native verifier'),
            (identity_helper, remote_identity_helper, identity_helper_sha, 'identity verifier'),
        ):
            _transfer_verified_file(
                runner,
                request.name,
                VerifiedFileTransfer(
                    source, remote, expected_sha,
                    'unsafe guest ' + label + ' path',
                    'cannot establish guest ' + label + ' state',
                    'guest ' + label + ' SHA mismatch',
                ),
            )
        runner.sbx(
            'exec', request.name, 'python3', remote_script,
            '--assets', remote_assets, '--expected-assets-sha', request.assets_sha,
            '--install-assets-runtime', request.digest,
        )
    workdir = request.workspace
    workspace_path = pathlib.PurePosixPath(workdir)
    if not workspace_path.is_absolute() or '..' in workspace_path.parts:
        raise Stop('workspace path is not a safe absolute path')
    config_dir = f'{runtime}/config/opencode'
    cloudflare_environment = (
        () if request.cloudflare is None else (
            f'OC_CF_ACCOUNT_ID={request.cloudflare.account_id}',
            f'OC_CF_GATEWAY_ID={request.cloudflare.gateway_id}',
            f'OC_CF_API_TOKEN={CLOUDFLARE_TOKEN_PLACEHOLDER}',
        )
    )
    runner.sbx(
        'exec', request.name, 'mkdir', '-p', '-m', '700', runtime,
        *(f'{runtime}/{directory}' for directory in
          ('home', 'home/.local/share', 'config', 'config/opencode',
           'state', 'cache', 'tmp')),
    )
    runner.sbx('exec', request.name, 'mkdir', '-p', '-m', '700',
               f'{runtime}/home/.local/share/opencode')
    if not unified_runtime:
        runner.sbx(
            'cp', str(request.config_file),
            f'{request.name}:{config_dir}/opencode.jsonc',
        )
    runtime_environment = (
        f'HOME={runtime}/home',
        'USER=agent',
        'SHELL=/bin/bash',
        'PATH=/usr/local/bin:/usr/bin:/bin',
        'TERM=xterm-256color',
        'LANG=C.UTF-8',
        f'XDG_CONFIG_HOME={runtime}/config',
        f'XDG_DATA_HOME={runtime}/home/.local/share',
        f'OPENCODE_DB={runtime}/home/.local/share/opencode/oc2.db',
        f'XDG_STATE_HOME={runtime}/state',
        f'XDG_CACHE_HOME={runtime}/cache',
        f'TMPDIR={runtime}/tmp',
        'OPENCODE_DISABLE_AUTOUPDATE=1',
        'OPENCODE_DISABLE_MODELS_FETCH=1',
        'OPENCODE_CONFIG_PROJECT_DISABLE=1',
        *cloudflare_environment,
    )
    helper = oauth_helper_source(HERE)
    if broker is not None and request.cloudflare is not None:
        raise Stop('Host Broker mode cannot be combined with the Cloudflare Gateway runtime')
    # OC2_PHASE5_RUNTIME_MODE_FIX_R2
    # Enforce Runtime directory privacy before OAuth Bootstrap.
    # mkdir -p -m does not repair an existing directory's mode.
    runtime_mode_program = '''import os
import re
import stat
import sys

path = sys.argv[1]
prefix = "/home/agent/workspace/oc2/runtime/"

if (
    not path.startswith(prefix)
    or re.fullmatch(r"[0-9a-f]{16}", path[len(prefix):]) is None
):
    raise SystemExit("invalid runtime path")

flags = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW
fd = os.open("/", flags)

try:
    for component in path.split("/")[1:]:
        next_fd = os.open(component, flags, dir_fd=fd)
        os.close(fd)
        fd = next_fd

    before = os.fstat(fd)

    if not stat.S_ISDIR(before.st_mode):
        raise SystemExit("runtime is not a directory")

    if before.st_uid != os.geteuid():
        raise SystemExit("runtime owner mismatch")

    os.fchmod(fd, 0o700)

    after = os.fstat(fd)

    if (
        before.st_dev != after.st_dev
        or before.st_ino != after.st_ino
        or before.st_uid != after.st_uid
        or stat.S_IMODE(after.st_mode) != 0o700
    ):
        raise SystemExit("runtime mode verification failed")

finally:
    os.close(fd)
'''

    runner.sbx(
        'exec', request.name,
        'python3', '-c', runtime_mode_program, runtime,
    )

    if broker is not None:
        _launch_via_host_broker(runner, request, broker, runtime_environment, workdir)
        return
    runner.sbx(
        'exec', '-w', workdir, request.name,
        'python3', '-c', GUEST_EXEC_WRAPPER, '--', *runtime_environment, '--',
        'python3', '-c', helper, request.cli, 'oc2_oauth.py',
    )
    runner.sbx(
        'exec', '-it', '-w', workdir, request.name,
        'python3', '-c', GUEST_EXEC_WRAPPER, '--', *runtime_environment, '--',
        request.cli, '--standalone', tty=True,
    )


def _launch_via_host_broker(
    runner: Runner,
    request: SandboxLaunch,
    broker: HostBrokerLaunch,
    runtime_environment: tuple[str, ...],
    workdir: str,
) -> None:
    """Place verified Guest artifacts, then start the launcher (stdin capability, no TTY).

    Skips the direct-provider OAuth bootstrap entirely. Any identity mismatch,
    artifact/config mismatch or TTY request stops the launch; there is no fallback.
    """
    try:
        runtime = oc2_host_broker.bind_identity(
            broker.selection, request.name, request.digest)
        if (broker.ca_certificate.sha256 != broker.selection.broker_ca_sha256
                or hashlib.sha256(broker.ca_certificate.data).hexdigest()
                != broker.ca_certificate.sha256):
            raise oc2_host_broker.HostBrokerError(
                'Host Broker CA certificate does not match the selected Runtime identity')
        expected_digest = oc2_host_broker_runtime.broker_runtime_identity(
            broker.selection, broker.artifacts.manifest_sha256,
            phase4_generator_fingerprint((
                HERE / 'oc2_host_broker.py', HERE / 'oc2_host_broker_runtime.py',
            )),
        )
        if request.digest != expected_digest:
            raise oc2_host_broker.HostBrokerError(
                'Runtime Identity does not match the Broker selection and artifacts')
        config_sha = oc2_host_broker_runtime.assert_broker_config(
            request.config_file, runtime)
        guest_argv = oc2_host_broker_runtime.build_guest_exec_args(
            broker.selection, request.cli, runtime, broker.prompt)
        with tempfile.TemporaryDirectory(prefix='oc2-broker-artifacts-') as staging:
            oc2_host_broker_runtime.place_artifacts(
                runner, request.name, runtime, broker.artifacts, config_sha,
                broker.ca_certificate, pathlib.Path(staging),
            )
    except oc2_host_broker.HostBrokerError as exc:
        raise Stop(str(exc)) from exc
    # No '-t'/'-it': stdin is the one-shot capability channel, never a terminal.
    broker_environment = (
        *runtime_environment,
        f'NODE_EXTRA_CA_CERTS={runtime}/broker/ca/host-broker-ca.pem',
        'OC2_HOST_BROKER_URL=' + broker.selection.url,
    )
    runner.sbx_feed(
        'exec', '-i', '-w', workdir, request.name,
        'python3', '-c', GUEST_EXEC_WRAPPER, '--', *broker_environment, '--',
        *guest_argv,
        data=broker.capability.reveal(),
    )


def _write_runner_sandbox_owner(sandbox: str) -> None:
    """Record exact Sandbox ownership only after successful create and Name readback."""
    names = ('OC2_ENV004_TASK_DIR', 'OC2_ENV004_RUN_ID', 'OC2_ENV004_SANDBOX_NAME')
    values = tuple(os.environ.get(name, '') for name in names)
    if not any(values):
        return
    task_dir_text, run_id, expected_sandbox = values
    if (not all(values) or re.fullmatch(r'[0-9a-f]{32}', run_id) is None
            or expected_sandbox != sandbox or sandbox != f'oc2-env004-m1-{run_id}'):
        raise Stop('Runner Sandbox ownership identity is invalid')
    task_dir = pathlib.Path(task_dir_text)
    evidence_dir = task_dir / 'evidence'
    try:
        task_info = task_dir.lstat()
        evidence_info = evidence_dir.lstat()
    except OSError:
        raise Stop('Runner Task evidence directory is unavailable') from None
    if (task_dir.is_symlink() or evidence_dir.is_symlink()
            or not stat.S_ISDIR(task_info.st_mode) or task_info.st_uid != os.geteuid()
            or stat.S_IMODE(task_info.st_mode) != 0o700
            or not stat.S_ISDIR(evidence_info.st_mode)
            or evidence_info.st_uid != os.geteuid()
            or stat.S_IMODE(evidence_info.st_mode) != 0o700):
        raise Stop('Runner Task evidence directory is unsafe')
    daemon_start_intent = _runner_marker(task_dir, 'daemon-start.intent')
    sandbox_create_intent = _runner_marker(task_dir, 'sandbox-create.intent')
    if not (daemon_start_intent and sandbox_create_intent):
        raise HostBrokerCleanupPartial(
            'Task Sandbox ownership intents are missing',
        )
    payload = f'run_id={run_id}\nsandbox={sandbox}\n'.encode('ascii')
    path = evidence_dir / 'sandbox-owned.intent'
    descriptor: int | None = None
    try:
        descriptor = os.open(
            path,
            os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | getattr(os, 'O_CLOEXEC', 0),
            0o600,
        )
        os.fchmod(descriptor, 0o600)
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1):
            raise OSError('unsafe Task Sandbox ownership marker')
        with os.fdopen(descriptor, 'wb', closefd=False) as output:
            output.write(payload)
            output.flush()
        os.fsync(descriptor)
    except OSError:
        raise Stop('Runner Task Sandbox ownership could not be recorded') from None
    finally:
        if descriptor is not None:
            os.close(descriptor)


def cleanup_host_broker_sandbox(
    runner: Runner,
    sandbox: str,
    resource: str | None = None,
    *,
    sandbox_owned: bool,
) -> oc2_network_gate.ScopedNetworkAllow | None:
    """Stop and remove only the verified Task Sandbox and its exact Broker rule."""
    if not sandbox_owned:
        raise HostBrokerCleanupPartial('Task Sandbox ownership was not confirmed')

    failures: list[str] = []
    sandbox_present = False
    sandbox_list_read = False
    sandbox_identity_valid = False
    allow_identity: oc2_network_gate.ScopedNetworkAllow | None = None
    try:
        names = runner.sbx('ls', '-q', capture=True).splitlines()
        sandbox_present = sandbox in names
        sandbox_list_read = True
    except Stop:
        failures.append('sandbox-list-before')

    if sandbox_present:
        sandbox_state: oc2_network_gate.SandboxState | None = None
        try:
            inspect = runner.sbx('inspect', sandbox, capture=True)
            sandbox_state = oc2_network_gate.sandbox_state(inspect, sandbox)
            sandbox_identity_valid = True
        except (Stop, oc2_network_gate.NetworkGateError):
            failures.append('sandbox-identity')
        if sandbox_identity_valid and sandbox_state is oc2_network_gate.SandboxState.RUNNING:
            try:
                runner.sbx('stop', sandbox)
            except Stop:
                failures.append('sandbox-stop')
            try:
                stopped = runner.sbx('inspect', sandbox, capture=True)
                oc2_network_gate.validate_sandbox_stopped(stopped, sandbox)
            except (Stop, oc2_network_gate.NetworkGateError):
                failures.append('sandbox-stop-readback')

    if sandbox_list_read and (not sandbox_present or sandbox_identity_valid):
        try:
            policy = runner.sbx('policy', 'ls', '--json', capture=True)
            allow_identity = (
                oc2_network_gate.find_task_broker_allow(policy, sandbox)
                if resource is None else
                oc2_network_gate.find_scoped_network_allow(policy, sandbox, resource)
            )
            if allow_identity is not None:
                oc2_network_gate.revoke_network_allow(runner, allow_identity)
        except (Stop, oc2_network_gate.NetworkGateError):
            failures.append('policy-revoke-or-readback')
    else:
        failures.append('policy-revoke-owner-identity')

    if sandbox_present and sandbox_identity_valid:
        try:
            runner.sbx('--no-input', 'rm', '--force', sandbox)
        except Stop:
            failures.append('sandbox-remove')

    try:
        remaining = runner.sbx('ls', '-q', capture=True).splitlines()
        if sandbox in remaining:
            failures.append('sandbox-remains')
    except Stop:
        failures.append('sandbox-removal-readback')

    try:
        final_policy = runner.sbx('policy', 'ls', '--json', capture=True)
        oc2_network_gate.validate_policy_listing(final_policy, sandbox, 'before')
    except (Stop, oc2_network_gate.NetworkGateError):
        failures.append('policy-removal-readback')

    if failures:
        detail = ', '.join(dict.fromkeys(failures))
        if allow_identity is not None:
            detail += (
                '; task-rule-id=' + allow_identity.rule_id
                + '; task-policy-id=' + allow_identity.policy_id
                + '; task-resource=' + allow_identity.resource
            )
        raise HostBrokerCleanupPartial(
            f'Task cleanup is partial for Sandbox {sandbox}: {detail}'
        )
    return allow_identity


def cleanup_host_broker_unit(
    runner: Runner,
    app_name: str,
    sandbox: str,
    *,
    daemon_owned: bool,
    sandbox_owned: bool,
) -> oc2_network_gate.ScopedNetworkAllow | None:
    """Clean the Task Sandbox and stop only its verified dedicated daemon."""
    if sandbox_owned and not daemon_owned:
        raise HostBrokerCleanupPartial('Task Sandbox ownership lacks a dedicated-daemon owner')
    try:
        status = runner.sbx('daemon', 'status', capture=True)
    except Stop:
        raise HostBrokerCleanupPartial('dedicated daemon status is unavailable') from None

    running = re.search(r'^\s*Status:\s*(?:●\s*)?running\s*$', status, re.MULTILINE)
    expected_socket = oc2_network_gate.expected_socket_path(
        app_name, pathlib.Path(os.environ.get(
            'XDG_STATE_HOME', str(pathlib.Path.home() / '.local' / 'state'),
        )).expanduser(),
    )
    if running is None:
        try:
            oc2_network_gate.validate_daemon_stopped(status, expected_socket)
        except oc2_network_gate.NetworkGateError:
            raise HostBrokerCleanupPartial('dedicated daemon state is unknown') from None
        if not sandbox_owned:
            return None
        try:
            runner.sbx('daemon', 'start', '--detach')
            oc2_network_gate.verify_dedicated_daemon(runner, app_name)
        except (Stop, oc2_network_gate.NetworkGateError):
            raise HostBrokerCleanupPartial(
                'dedicated daemon could not be started for Task cleanup'
            ) from None
    elif not daemon_owned:
        raise HostBrokerCleanupPartial('refusing to stop an unowned dedicated daemon')
    else:
        try:
            oc2_network_gate.verify_dedicated_daemon(runner, app_name)
        except (Stop, oc2_network_gate.NetworkGateError):
            raise HostBrokerCleanupPartial('dedicated daemon identity is invalid') from None

    failures: list[str] = []
    allow_identity: oc2_network_gate.ScopedNetworkAllow | None = None
    if sandbox_owned:
        try:
            allow_identity = cleanup_host_broker_sandbox(
                runner, sandbox, None, sandbox_owned=True,
            )
        except HostBrokerCleanupPartial as exc:
            failures.append(str(exc))
    else:
        try:
            names = runner.sbx('ls', '-q', capture=True).splitlines()
        except Stop:
            raise HostBrokerCleanupPartial(
                'Sandbox inventory unavailable without a Task ownership receipt'
            ) from None
        if names:
            raise HostBrokerCleanupPartial(
                'Sandbox inventory is non-empty without a Task ownership receipt'
            )
        try:
            listing = runner.sbx('policy', 'ls', '--json', capture=True)
            oc2_network_gate.validate_policy_listing(listing, sandbox, 'before')
        except (Stop, oc2_network_gate.NetworkGateError):
            raise HostBrokerCleanupPartial(
                'Network policy is not at the no-Task-resource baseline'
            ) from None

    try:
        runner.sbx('daemon', 'stop')
    except Stop:
        failures.append('dedicated daemon stop')
    try:
        stopped = runner.sbx('daemon', 'status', capture=True)
        oc2_network_gate.validate_daemon_stopped(stopped, expected_socket)
    except (Stop, oc2_network_gate.NetworkGateError):
        failures.append('dedicated daemon stop readback')
    if failures:
        raise HostBrokerCleanupPartial(
            'Task cleanup is partial: ' + '; '.join(failures)
        )
    return allow_identity


def _runner_marker(task_dir: pathlib.Path, filename: str) -> bool:
    path = task_dir / 'evidence' / filename
    descriptor: int | None = None
    try:
        descriptor = os.open(
            path, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | getattr(os, 'O_CLOEXEC', 0),
        )
    except FileNotFoundError:
        return False
    except OSError:
        raise HostBrokerCleanupPartial('Task cleanup marker could not be read') from None
    try:
        info = os.fstat(descriptor)
        if (not stat.S_ISREG(info.st_mode) or info.st_uid != os.geteuid()
                or stat.S_IMODE(info.st_mode) != 0o600 or info.st_nlink != 1
                or info.st_size > 128):
            raise HostBrokerCleanupPartial('Task cleanup marker is unsafe')
        data = os.read(descriptor, 129)
        after = os.fstat(descriptor)
        if (len(data) != info.st_size or (info.st_dev, info.st_ino, info.st_size)
                != (after.st_dev, after.st_ino, after.st_size)):
            raise HostBrokerCleanupPartial('Task cleanup marker changed while reading')
    except OSError:
        raise HostBrokerCleanupPartial('Task cleanup marker could not be read') from None
    finally:
        os.close(descriptor)
    expected = {
        'daemon-start.intent': b'OC2_ENV004_DAEMON_START_INTENT\n',
        'sandbox-create.intent': b'OC2_ENV004_SANDBOX_CREATE_INTENT\n',
        'broker-start.intent': b'OC2_ENV004_BROKER_START_INTENT\n',
        'sandbox-owned.intent': (
            f"run_id={os.environ.get('OC2_ENV004_RUN_ID', '')}\n"
            f"sandbox={os.environ.get('OC2_ENV004_SANDBOX_NAME', '')}\n"
        ).encode('utf-8'),
    }.get(filename)
    if expected is None or data != expected:
        raise HostBrokerCleanupPartial('Task cleanup marker content is invalid')
    return True


def _write_cleanup_result(task_dir: pathlib.Path, status: str) -> None:
    path = task_dir / 'evidence' / 'cleanup-result.txt'
    payload = (status + '\n').encode('utf-8')
    try:
        descriptor = os.open(
            path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0),
            0o600,
        )
        with os.fdopen(descriptor, 'wb') as output:
            output.write(payload)
            output.flush()
            os.fsync(output.fileno())
    except OSError:
        raise HostBrokerCleanupPartial('Task cleanup result evidence could not be written') from None


def _cleanup_host_broker_from_unit() -> int:
    if getpass.getuser() != 'y_ohi' or os.geteuid() == 0:
        raise HostBrokerCleanupPartial('Cleanup must run as the Human Owner inside the Task Unit')
    run_id = os.environ.get('OC2_ENV004_RUN_ID', '')
    unit_name = os.environ.get('OC2_ENV004_UNIT_NAME', '')
    invocation_id = os.environ.get('INVOCATION_ID', '')
    systemd_unit = os.environ.get('SYSTEMD_UNIT', unit_name)
    expected_task_dir = pathlib.Path.home() / '.local' / 'share' / 'oc2' / 'vms' / 'host-m1-accept-001'
    task_dir_text = os.environ.get('OC2_ENV004_TASK_DIR', '')
    if (re.fullmatch(r'[0-9a-f]{32}', run_id) is None
            or unit_name != f'oc2-env004-host-m1-{run_id}.service'
            or systemd_unit != unit_name
            or re.fullmatch(r'[0-9a-f]{32}', invocation_id) is None
            or task_dir_text != str(expected_task_dir)):
        raise HostBrokerCleanupPartial('Cleanup systemd Task identity is invalid')
    task_dir = expected_task_dir
    if (task_dir.is_symlink() or not task_dir.is_dir()
            or stat.S_IMODE(task_dir.stat().st_mode) != 0o700):
        raise HostBrokerCleanupPartial('Cleanup Task directory is unsafe')
    evidence_dir = task_dir / 'evidence'
    if (evidence_dir.is_symlink() or not evidence_dir.is_dir()
            or stat.S_IMODE(evidence_dir.stat().st_mode) != 0o700):
        raise HostBrokerCleanupPartial('Cleanup Evidence directory is unsafe')
    sandbox = os.environ.get('OC2_ENV004_SANDBOX_NAME', '')
    if sandbox != f'oc2-env004-m1-{run_id}':
        raise HostBrokerCleanupPartial('Cleanup Sandbox ownership identity is invalid')
    try:
        daemon_owned = _runner_marker(task_dir, 'daemon-start.intent')
        sandbox_attempted = _runner_marker(task_dir, 'sandbox-create.intent')
        sandbox_owned = _runner_marker(task_dir, 'sandbox-owned.intent')
    except HostBrokerCleanupPartial as exc:
        raise HostBrokerCleanupPartial(
            f'Cleanup identity for Sandbox {sandbox} is unavailable: {exc}'
        ) from None
    if ((sandbox_attempted and not daemon_owned)
            or (sandbox_owned and not sandbox_attempted)):
        raise HostBrokerCleanupPartial(
            f'Cleanup ownership markers conflict for Sandbox {sandbox}'
        )
    state_home = os.environ.get('XDG_STATE_HOME', '')
    expected_state_home = str(pathlib.Path.home() / '.local' / 'state')
    if state_home != expected_state_home:
        raise HostBrokerCleanupPartial('Cleanup XDG state root is not the fixed Owner path')
    app_name = 'oc2-env004-isolation'
    runner = Runner(getpass.getuser(), app_name=app_name)
    if not daemon_owned:
        try:
            status = runner.sbx('daemon', 'status', capture=True)
        except Stop:
            raise HostBrokerCleanupPartial(
                'Dedicated daemon state is unavailable without an ownership marker'
            ) from None
        expected_socket = oc2_network_gate.expected_socket_path(
            app_name, pathlib.Path(state_home),
        )
        try:
            oc2_network_gate.validate_daemon_stopped(status, expected_socket)
        except oc2_network_gate.NetworkGateError:
            raise HostBrokerCleanupPartial(
                'Dedicated daemon is running without a Task ownership marker'
            ) from None
        _write_cleanup_result(task_dir, 'status=NO_RESOURCES;daemon=stopped')
        print('OC2_CLEANUP_COMPLETE: no Task resources were started')
        return 0
    try:
        allow_identity = cleanup_host_broker_unit(
            runner, app_name, sandbox, daemon_owned=daemon_owned,
            sandbox_owned=sandbox_owned,
        )
        rule_id = 'none' if allow_identity is None else allow_identity.rule_id
        policy_id = 'none' if allow_identity is None else allow_identity.policy_id
        sandbox_identity = (
            'name:' + sandbox if allow_identity is None else allow_identity.sandbox_id
        )
        resource = 'none' if allow_identity is None else allow_identity.resource
        _write_cleanup_result(
            task_dir,
            f'status=CLEAN;unit={unit_name};sandbox={sandbox};sandbox_identity={sandbox_identity};'
            f'rule_id={rule_id};policy_id={policy_id};resource={resource};daemon=stopped',
        )
    except HostBrokerCleanupPartial as exc:
        _write_cleanup_result(
            task_dir, f'status=PARTIAL;unit={unit_name};sandbox={sandbox};detail={exc}',
        )
        raise
    print(f'OC2_CLEANUP_COMPLETE: sandbox={sandbox}; daemon=stopped')
    return 0


def _run_host_broker(
    args: argparse.Namespace,
    workspace_manifest: WorkspaceManifest,
    selection: oc2_host_broker.HostBrokerSelection,
    ca_certificate: oc2_host_broker.BrokerCaCertificate,
) -> int:
    """Broker-only launch: no APM export, no credential Mixin, no OAuth bootstrap."""
    if (args.host_broker_cli_archive is None
            or not args.host_broker_cli_archive.is_absolute()):
        raise Stop('--host-broker-cli-archive must be an absolute path in Host Broker mode')
    if args.host_broker_artifacts is None:
        raise Stop('--host-broker-artifacts (trusted local oc-cf-aig-subscription checkout) is required')
    try:
        app_name = oc2_network_gate.validate_app_name(args.host_broker_app_name)
    except oc2_network_gate.NetworkGateError as exc:
        raise Stop(str(exc)) from exc
    prompt = oc2_host_broker_runtime.validate_prompt(args.host_broker_prompt)
    manifest, manifest_sha = oc2_host_broker_runtime.load_manifest()
    artifacts = oc2_host_broker_runtime.verify_source(
        args.host_broker_artifacts, manifest, manifest_sha)
    if (ca_certificate.sha256 != selection.broker_ca_sha256
            or hashlib.sha256(ca_certificate.data).hexdigest() != ca_certificate.sha256):
        raise Stop('Host Broker CA certificate does not match the selected Runtime identity')
    fingerprint = phase4_generator_fingerprint((
        HERE / 'oc2_host_broker.py', HERE / 'oc2_host_broker_runtime.py',
    ))
    runtime_sha = oc2_host_broker_runtime.broker_runtime_identity(
        selection, manifest_sha, fingerprint)
    runtime = oc2_host_broker.bind_identity(selection, args.sandbox, runtime_sha)
    oc2_host_broker.check_capability_fd(selection.capability_fd)
    oc2_host_broker.probe_broker(selection.url, ca_certificate.data)
    if not shutil.which('sbx'):
        raise Stop('Docker Sandboxes CLI was not found')
    runner = Runner(getpass.getuser(), app_name=app_name)
    with tempfile.TemporaryDirectory(prefix='oc2-broker-') as temporary:
        temporary_path = pathlib.Path(temporary)
        config_file = temporary_path / 'opencode.jsonc'
        config_file.write_bytes(oc2_host_broker_runtime.config_bytes(runtime))
        cli_download_dir = temporary_path / 'cli-download'
        cli_download_dir.mkdir(mode=0o700)
        cli_binary = download_verified_cli(
            cli_download_dir, local_archive=args.host_broker_cli_archive,
        )
        print('OC2_CLI_ARTIFACT_VERIFIED: v2.2.5 sha256=' + CLI_ASSET_SHA256)
        try:
            oc2_network_gate.verify_dedicated_daemon(runner, app_name)
            initial_policy = runner.sbx('policy', 'ls', '--json', capture=True)
            oc2_network_gate.validate_policy_listing(initial_policy, args.sandbox, 'global')
        except oc2_network_gate.NetworkGateError as exc:
            raise Stop(str(exc)) from exc
        sandbox_version = runner.sbx('version', capture=True).strip()
        if re.search(r'\bv\d+\.\d+\.\d+\b', sandbox_version) is None:
            raise Stop('could not verify Docker Sandboxes version')
        print('OC2_DOCKER_SANDBOXES: ' + sandbox_version)
        existing = {line.strip() for line in runner.sbx('ls', '-q', capture=True).splitlines()}
        if args.sandbox in existing:
            raise Stop('Sandbox name already exists; refusing to reuse or rebuild it')
        print('OC2: creating mountless shell Sandbox ' + args.sandbox
              + ' (no Kit, credential Mixin, or direct-provider egress allowance)')
        sandbox_owned = False
        try:
            try:
                runner.sbx(
                    'create', '--pull', 'never', '--name', args.sandbox,
                    HOST_BROKER_SHELL_WORKLOAD,
                )
            except SandboxCommandTimeout:
                # v0.53.0 cancellation is prompt, but a hard subprocess timeout
                # cannot prove whether the daemon registered the named Sandbox.
                # Claim ownership only after an inventory and exact identity readback.
                names = runner.sbx('ls', '-q', capture=True).splitlines()
                if args.sandbox not in names:
                    raise
                inspect = runner.sbx('inspect', args.sandbox, capture=True)
                oc2_network_gate.validate_sandbox_identity(inspect, args.sandbox)
                _write_runner_sandbox_owner(args.sandbox)
                sandbox_owned = True
                raise
            inspect = runner.sbx('inspect', args.sandbox, capture=True)
            oc2_network_gate.validate_sandbox_identity(inspect, args.sandbox)
            _write_runner_sandbox_owner(args.sandbox)
            sandbox_owned = True
            created_policy = runner.sbx('policy', 'ls', '--json', capture=True)
            oc2_network_gate.validate_policy_listing(
                created_policy, args.sandbox, 'before',
            )
            broker_port = urlsplit(selection.url).port
            if broker_port is None:
                raise oc2_network_gate.NetworkGateError('Broker URL has no port')
            allow_identity = oc2_network_gate.run_network_gate(
                runner, args.sandbox, broker_port,
            )
            print(
                f'OC2_NETWORK_POLICY_GATE_PASS: sandbox={allow_identity.sandbox} '
                f'rule_id={allow_identity.rule_id} policy_id={allow_identity.policy_id} '
                f'resource={allow_identity.resource}'
            )
            broker_host = urlsplit(selection.url).hostname
            if broker_host is None:
                raise oc2_network_gate.NetworkGateError('Broker URL has no hostname')
            oc2_network_gate.probe_guest_broker(
                runner, args.sandbox, broker_host, broker_port, ca_certificate.data,
            )
            print('OC2_GUEST_TLS_AND_EGRESS_GATE_PASS')
            cli = provision_host_broker_cli(runner, args.sandbox, cli_binary)
            workdir = transfer_workspace(
                runner, args.sandbox, temporary_path / 'workspace-snapshot',
                workspace_manifest, runner.user,
            )
            capability = oc2_host_broker.read_capability(selection.capability_fd)
            print(f'OC2_READY: sandbox={args.sandbox} opencode=v{VERSION} broker=host')
            launch(
                runner,
                SandboxLaunch(args.sandbox, runtime_sha, cli, workdir, config_file),
                HostBrokerLaunch(selection, capability, artifacts, ca_certificate, prompt),
            )
        except (oc2_network_gate.NetworkGateError, oc2_host_broker.HostBrokerError,
                Stop, OSError) as exc:
            error_type = (
                SandboxCommandTimeout
                if isinstance(exc, SandboxCommandTimeout) else Stop
            )
            if not sandbox_owned:
                raise error_type(
                    'Host Broker post-create step failed; Sandbox was not removed because '
                    f'ownership was not recorded: {exc}'
                ) from exc
            try:
                runner.sbx('rm', args.sandbox)
            except Stop as cleanup_error:
                raise error_type(
                    f'Host Broker post-create step failed; owned Sandbox cleanup also failed: '
                    f'{cleanup_error}'
                ) from cleanup_error
            raise error_type(
                f'Host Broker post-create step failed; owned Sandbox was removed: {exc}'
            ) from exc
    return 0


def _session_action(args: argparse.Namespace, workspace: pathlib.Path,
                    state_root: pathlib.Path, *, collect: bool,
                    offline_acceptance_fixture: bool = False,
                    sandbox_acceptance_no_provider: bool = False) -> int:
    sessions = importlib.import_module('oc2_session')
    workspaces = importlib.import_module('oc2_workspace')

    session = sessions.load(state_root, workspace)
    if session.sandbox != args.sandbox:
        raise Stop('requested Sandbox does not match the saved transfer receipt')
    session_image_identity = None
    if collect and not offline_acceptance_fixture:
        session_image_identity = _session_sbx_image_identity(session)
    acceptance_session = (
        session.sandbox_acceptance_no_provider
        or session.image_reference == SHELL_WORKLOAD
    )
    if acceptance_session and not sandbox_acceptance_no_provider:
        raise Stop('Sandbox acceptance Session requires its dedicated mode')
    if offline_acceptance_fixture and (
        session.sandbox_id != _OFFLINE_ACCEPTANCE_SANDBOX_ID
        or session.remote != _offline_acceptance_remote(workspace)
    ):
        raise Stop('saved Session is not an offline acceptance fixture')
    if sandbox_acceptance_no_provider:
        acceptance_identity = _session_sbx_image_identity(session)
        if (not acceptance_session
                or not _session_matches_sbx_image_identity(session, acceptance_identity)):
            raise Stop('saved Session image identity does not match Sandbox acceptance')
    if session.applied:
        raise Stop('this OC2 transfer has already been applied')
    if collect:
        if session.collected:
            raise Stop('changes have already been collected for this transfer')
        collected = session.directory / 'collected'
        if collected.exists() or collected.is_symlink():
            raise Stop('collection destination already exists')
        if offline_acceptance_fixture:
            fixture_guest = session.directory / _OFFLINE_ACCEPTANCE_GUEST
            if fixture_guest.is_symlink() or not fixture_guest.is_dir():
                raise Stop('offline acceptance fixture workspace is missing or unsafe')
            candidate = workspaces.snapshot(
                fixture_guest, profile=session.manifest.profile,
            )
            workspaces.materialize(fixture_guest, collected, candidate)
        else:
            runner = Runner(args.sbx_user)
            if not is_compatible_sandbox(runner, session.sandbox, session.sandbox_id):
                raise Stop('the recorded Sandbox no longer exists')
            if session_image_identity is None:
                raise Stop('SBX_IDENTITY_MISSING: collection identity is unavailable')
            assembled_identity = verify_sbx_native_sandbox_image_identity(
                runner, session.sandbox, session_image_identity, session.sandbox_id,
            )
            if not _session_matches_sbx_assembled_image_identity(
                session, assembled_identity,
            ):
                raise Stop('saved Session assembled Image identity mismatch')
            try:
                with tempfile.TemporaryDirectory(prefix='oc2-collect-', dir='/tmp') as temp:
                    staging = pathlib.Path(temp)
                    incoming = staging / 'incoming'
                    grant_collection_directory_access(staging, args.sbx_user)
                    try:
                        runner.sbx('cp', f'{session.sandbox}:{session.remote}', str(incoming))
                        grant_collected_workspace_access(
                            incoming, args.sbx_user, getpass.getuser(),
                        )
                        candidate = workspaces.snapshot(
                            incoming, profile=session.manifest.profile,
                        )
                        workspaces.materialize(incoming, collected, candidate)
                    finally:
                        if incoming.exists() or incoming.is_symlink():
                            run_operator(args.sbx_user, 'rm', '-rf', '--', str(incoming))
            except BaseException:
                if collected.exists() and not collected.is_symlink():
                    shutil.rmtree(collected, ignore_errors=True)
                raise
        if sandbox_acceptance_no_provider:
            _record_sandbox_acceptance_collection(session, candidate, collected)
        before = {item.path: item for item in session.manifest.files}
        after = {item.path: item for item in candidate.files}
        for relative in sorted(before.keys() | after.keys()):
            if relative not in before:
                status = 'ADDED'
            elif relative not in after:
                status = 'DELETED'
            elif before[relative] != after[relative]:
                status = 'MODIFIED'
            else:
                continue
            print(f'{status}: {relative}')
        sessions.update(session, collected=True)
        print('COLLECTED_FOR_REVIEW: ' + str(collected))
        return 0


    if not session.collected:
        raise Stop('run --collect before --apply')
    collected = session.directory / 'collected'
    changed = workspaces.apply_changes(
        workspace, collected, session.manifest, approved=True,
        allow_deletions=args.allow_deletions,
    )
    sessions.update(session, applied=True)
    print('APPLIED: ' + str(len(changed)) + ' reviewed paths')
    return 0


def _record_sandbox_acceptance_collection(
    session: Session,
    candidate: WorkspaceManifest,
    collected: pathlib.Path,
) -> None:
    fixture = next(
        (entry for entry in candidate.files if entry.path == _SANDBOX_ACCEPTANCE_FIXTURE),
        None,
    )
    expected_sha256 = hashlib.sha256(_SANDBOX_ACCEPTANCE_CONTENT).hexdigest()
    if (fixture is None or fixture.size != len(_SANDBOX_ACCEPTANCE_CONTENT)
            or fixture.sha256 != expected_sha256):
        if collected.exists() and not collected.is_symlink():
            shutil.rmtree(collected, ignore_errors=True)
        raise Stop('collected Sandbox acceptance fixture identity or hash mismatch')
    evidence = {
        'schema': 'dotfiles-ai/oc2-sandbox-acceptance-collection/v1',
        'session_id': session.session_id,
        'generation': session.generation,
        'sandbox_id': session.sandbox_id,
        'create_image_reference': session.create_image_reference,
        'requested_kit_reference': session.requested_kit_reference,
        'resolved_kit_digest': session.resolved_kit_digest,
        'observed_sandbox_id': session.observed_sandbox_id,
        'assembled_image_reference': session.assembled_image_reference,
        'observed_assembled_image_digest': (
            session.observed_assembled_image_digest
        ),
        'observed_kit_references': session.observed_kit_references,
        'image_evidence_source': session.image_evidence_source,
        'image_verification_status': session.image_verification_status,
        'artifact': {
            'path': fixture.path,
            'size': fixture.size,
            'sha256': fixture.sha256,
        },
    }
    path = session.directory / 'collected-evidence.json'
    descriptor = os.open(
        path,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0),
        0o600,
    )
    with os.fdopen(descriptor, 'wb') as stream:
        _ = stream.write(
            (json.dumps(evidence, sort_keys=True, separators=(',', ':')) + '\n').encode(),
        )


def _sandbox_acceptance_create_args(
    name: str,
    image_identity: SbxNativeImageIdentity,
) -> list[str]:
    if image_identity.template_id is None:
        raise Stop('SBX_IDENTITY_MISSING: verified Kit template record is required')
    return [
        'create', '--pull', 'never', '--name', name,
        image_identity.create_image_reference,
    ]


def _validate_sandbox_acceptance_workspace(workspace: pathlib.Path) -> pathlib.Path:
    if workspace.is_symlink():
        raise Stop('acceptance Workspace root must not be a symlink')
    try:
        root = workspace.resolve(strict=True)
        temporary_root = pathlib.Path(tempfile.gettempdir()).resolve(strict=True)
        repository_root = REPO_ROOT.resolve(strict=True)
    except OSError as exc:
        raise Stop('acceptance Workspace is unavailable') from exc
    if (not root.is_dir() or root == temporary_root
            or not root.is_relative_to(temporary_root)
            or root == repository_root or root.is_relative_to(repository_root)):
        raise Stop('acceptance requires a dedicated temporary Git Workspace')
    try:
        git_root = subprocess.run(
            ['git', '-C', str(root), 'rev-parse', '--show-toplevel'],
            capture_output=True, text=True, check=False, timeout=10,
        )
        if (git_root.returncode != 0
                or pathlib.Path(git_root.stdout.strip()).resolve(strict=True) != root):
            raise Stop('acceptance Workspace must be the root of a Git worktree')
        status = subprocess.run(
            ['git', '-C', str(root), 'status', '--porcelain=v1', '--untracked-files=all'],
            capture_output=True, text=True, check=False, timeout=10,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise Stop('acceptance Git Workspace could not be verified') from exc
    if status.returncode != 0:
        raise Stop('acceptance Git Workspace status could not be verified')
    if status.stdout:
        raise Stop('acceptance Git Workspace must be clean')
    return root


def _run_sandbox_acceptance_fixture(
    runner: Runner,
    sandbox: str,
    remote: str,
    *,
    operation: str,
) -> str:
    if operation not in {'create', 'verify'}:
        raise Stop('invalid Sandbox acceptance Fixture operation')
    fixture_path = remote + '/' + _SANDBOX_ACCEPTANCE_FIXTURE
    output = runner.sbx(
        'exec', sandbox, 'python3', '-I', '-c',
        _SANDBOX_ACCEPTANCE_GUEST_SCRIPT, operation, fixture_path,
        capture=True,
    )
    expected = hashlib.sha256(_SANDBOX_ACCEPTANCE_CONTENT).hexdigest()
    if output.strip() != expected:
        raise Stop('Sandbox acceptance Fixture identity or hash mismatch')
    return expected


def _sandbox_acceptance_action(
    args: argparse.Namespace,
    workspace: pathlib.Path,
    state_root: pathlib.Path,
    *,
    workspace_explicit: bool,
) -> int:
    blocked_options = (
        args.offline_acceptance_fixture,
        args.sbx_user != getpass.getuser(),
        args.dry_run, args.prepare_only, args.verification_only, args.phase4_plugins,
        args.provision_artifacts, args.allow_paid_inference,
        args.use_cloudflare_ai_gateway, args.use_host_broker,
        args.host_broker_cleanup_only, args.plugin_dir is not None,
        args.akane_artifact is not None, args.sibyl_artifact is not None,
        args.superpowers_checkout is not None, args.host_broker_app_name is not None,
        args.host_broker_url is not None, args.host_broker_ca_cert is not None,
        args.host_broker_mode is not None, args.host_broker_sandbox_label is not None,
        args.host_broker_capability_fd is not None,
        args.host_broker_artifacts is not None,
        args.host_broker_cli_archive is not None, args.host_broker_prompt is not None,
        args.host_broker_fixture_root is not None,
    )
    if args.apply or args.allow_deletions or any(blocked_options):
        raise Stop(
            'Sandbox acceptance cannot be combined with apply, deletion approval, '
            'Provider, credential, Runtime, or offline-fixture options',
        )
    if not workspace_explicit:
        raise Stop('Sandbox acceptance requires an explicit temporary --workspace')
    workspace = _validate_sandbox_acceptance_workspace(workspace)
    if not NAME_RE.fullmatch(args.sandbox):
        raise Stop('invalid Sandbox name')
    if not shutil.which('sbx'):
        raise Stop('Docker Sandboxes CLI was not found')

    runner = Runner(args.sbx_user)
    sandbox_version = runner.sbx('version', capture=True).strip()
    if re.search(r'\bv\d+\.\d+\.\d+\b', sandbox_version) is None:
        raise Stop('could not verify Docker Sandboxes version')
    create_help = runner.sbx('create', '--help', capture=True)
    if '--pull' not in create_help:
        raise Stop('installed Docker Sandboxes CLI does not support pull prevention')
    image_identity = resolve_sbx_native_workload_image_identity(runner)

    sessions = importlib.import_module('oc2_session')
    workspaces = importlib.import_module('oc2_workspace')
    saved_session = sessions.load_if_exists(state_root, workspace)
    if args.collect:
        if saved_session is None:
            raise Stop('no saved Sandbox acceptance Session is available to collect')
        if (saved_session.sandbox != args.sandbox
                or not saved_session.sandbox_acceptance_no_provider
                or not _session_matches_sbx_image_identity(saved_session, image_identity)):
            raise Stop('saved Sandbox acceptance Session identity mismatch')
        if saved_session.applied:
            raise Stop('Sandbox acceptance Session cannot be applied')
        if saved_session.collected:
            raise Stop('Sandbox acceptance Session is already collected')
        observed_id = verified_sandbox_id(runner, saved_session.sandbox)
        if observed_id != saved_session.sandbox_id:
            raise Stop('Sandbox identity mismatch; refusing collect')
        assembled_identity = verify_sbx_native_sandbox_image_identity(
            runner, saved_session.sandbox, image_identity, observed_id,
        )
        if not _session_matches_sbx_assembled_image_identity(
            saved_session, assembled_identity,
        ):
            raise Stop('saved Sandbox acceptance assembled Image identity mismatch')
        if runner.directory_status(saved_session.sandbox, saved_session.remote) != 10:
            raise Stop('recorded Guest workspace is missing or unsafe')
        _run_sandbox_acceptance_fixture(
            runner, saved_session.sandbox, saved_session.remote, operation='verify',
        )
        return _session_action(
            args, workspace, state_root, collect=True,
            sandbox_acceptance_no_provider=True,
        )

    if saved_session is not None:
        if (saved_session.sandbox != args.sandbox
                or not saved_session.sandbox_acceptance_no_provider
                or not _session_matches_sbx_image_identity(saved_session, image_identity)):
            raise Stop('saved Sandbox acceptance Session identity mismatch')
        if saved_session.applied or saved_session.collected:
            raise Stop('completed Sandbox acceptance Session requires a new temporary Workspace')
        observed_id = verified_sandbox_id(runner, saved_session.sandbox)
        if observed_id != saved_session.sandbox_id:
            raise Stop('Sandbox identity mismatch; refusing reuse')
        assembled_identity = verify_sbx_native_sandbox_image_identity(
            runner, saved_session.sandbox, image_identity, observed_id,
        )
        if not _session_matches_sbx_assembled_image_identity(
            saved_session, assembled_identity,
        ):
            raise Stop('saved Sandbox acceptance assembled Image identity mismatch')
        if runner.directory_status(saved_session.sandbox, saved_session.remote) != 10:
            raise Stop('recorded Guest workspace is missing or unsafe')
        _run_sandbox_acceptance_fixture(
            runner, saved_session.sandbox, saved_session.remote, operation='verify',
        )
        print(
            f'OC2_SANDBOX_ACCEPTANCE_RESUMED: sandbox={saved_session.sandbox} '
            f'session={saved_session.session_id} generation={saved_session.generation}',
        )
        return 0

    existing = {
        line.strip() for line in runner.sbx('ls', '-q', capture=True).splitlines()
        if line.strip()
    }
    if args.sandbox in existing:
        raise Stop(
            'Sandbox already exists without a matching acceptance Session; '
            'refusing reuse or recreation',
        )

    profile_id = workspace_transfer_profile(workspace)
    workspace_profile = workspaces.profile_by_id(profile_id)
    manifest = workspaces.snapshot(workspace, profile=workspace_profile)
    if any(entry.path == _SANDBOX_ACCEPTANCE_FIXTURE for entry in manifest.files):
        raise Stop('temporary Workspace already contains the reserved acceptance Fixture path')

    runner.sbx(*_sandbox_acceptance_create_args(args.sandbox, image_identity))
    sandbox_id = verified_sandbox_id(runner, args.sandbox)
    assembled_identity = verify_sbx_native_sandbox_image_identity(
        runner, args.sandbox, image_identity, sandbox_id,
    )
    with tempfile.TemporaryDirectory(prefix='oc2-acceptance-snapshot-') as temporary:
        remote = transfer_workspace(
            runner, args.sandbox, pathlib.Path(temporary) / 'workspace-snapshot',
            manifest, runner.user,
        )
    session = sessions.create(
        state_root,
        args.sandbox,
        remote,
        manifest,
        sandbox_id=sandbox_id,
        create_image_reference=image_identity.create_image_reference,
        requested_kit_reference=image_identity.requested_kit_reference,
        resolved_kit_digest=image_identity.resolved_kit_digest,
        observed_sandbox_id=assembled_identity.sandbox_id,
        assembled_image_reference=assembled_identity.assembled_image_reference,
        observed_assembled_image_digest=(
            assembled_identity.observed_assembled_image_digest
        ),
        observed_kit_references=assembled_identity.observed_kit_references,
        image_evidence_source=(
            image_identity.evidence_source + '; ' + assembled_identity.evidence_source
        ),
        image_verification_status='VERIFIED',
        sandbox_acceptance_no_provider=True,
    )
    _run_sandbox_acceptance_fixture(
        runner, session.sandbox, session.remote, operation='create',
    )
    print(
        f'OC2_SANDBOX_ACCEPTANCE_LAUNCHED: sandbox={session.sandbox} '
        f'session={session.session_id} generation={session.generation} '
        f'kit={session.resolved_kit_digest} '
        f'assembled={session.assembled_image_reference}@'
        f'{session.observed_assembled_image_digest}',
    )
    return 0


def _offline_acceptance_remote(workspace: pathlib.Path) -> str:
    workspace_id = hashlib.sha256(
        os.fsencode(workspace.resolve(strict=True)),
    ).hexdigest()[:32]
    return f'{ROOT}/projects/{workspace_id}'


def _offline_acceptance_action(
    args: argparse.Namespace,
    workspace: pathlib.Path,
    state_root: pathlib.Path,
) -> int:
    blocked_options = (
        args.dry_run, args.prepare_only, args.verification_only, args.phase4_plugins,
        args.provision_artifacts, args.allow_paid_inference,
        args.use_cloudflare_ai_gateway, args.use_host_broker,
        args.host_broker_cleanup_only, args.plugin_dir is not None,
        args.akane_artifact is not None, args.sibyl_artifact is not None,
        args.superpowers_checkout is not None, args.host_broker_app_name is not None,
        args.host_broker_url is not None, args.host_broker_ca_cert is not None,
        args.host_broker_mode is not None, args.host_broker_sandbox_label is not None,
        args.host_broker_capability_fd is not None,
        args.host_broker_artifacts is not None,
        args.host_broker_cli_archive is not None, args.host_broker_prompt is not None,
        args.host_broker_fixture_root is not None,
    )
    if args.apply or args.allow_deletions or any(blocked_options):
        raise Stop(
            'offline acceptance cannot be combined with apply, deletion approval, '
            'provider, credential, Runtime, or Sandbox options',
        )
    if workspace.is_symlink():
        raise Stop('workspace root must not be a symlink')
    workspace = workspace.resolve(strict=True)
    if not workspace.is_dir():
        raise Stop('workspace is not a directory')
    if not NAME_RE.fullmatch(args.sandbox):
        raise Stop('invalid Sandbox name')

    if args.collect:
        print(f'OC2_OFFLINE_ACCEPTANCE_COLLECT: sandbox={args.sandbox}')
        return _session_action(
            args, workspace, state_root, collect=True,
            offline_acceptance_fixture=True,
        )

    sessions = importlib.import_module('oc2_session')
    workspaces = importlib.import_module('oc2_workspace')
    saved_session = sessions.load_if_exists(state_root, workspace)
    if saved_session is not None and saved_session.sandbox != args.sandbox:
        raise Stop('requested Sandbox does not match the saved transfer receipt')
    if saved_session is not None and (
        saved_session.sandbox_id != _OFFLINE_ACCEPTANCE_SANDBOX_ID
        or saved_session.remote != _offline_acceptance_remote(workspace)
    ):
        raise Stop('saved Session is not an offline acceptance fixture')
    if saved_session is not None and not saved_session.applied:
        if saved_session.collected:
            raise Stop('offline acceptance Session is already collected; refusing to resume')
        fixture_guest = saved_session.directory / _OFFLINE_ACCEPTANCE_GUEST
        if fixture_guest.is_symlink() or not fixture_guest.is_dir():
            raise Stop('offline acceptance fixture workspace is missing or unsafe')
        print(
            f'OC2_OFFLINE_ACCEPTANCE_RESUMED: sandbox={args.sandbox} '
            f'session={saved_session.session_id} fixture={fixture_guest}',
        )
        return 0

    manifest = workspaces.snapshot(workspace)
    if any(item.path == _OFFLINE_ACCEPTANCE_CHANGE for item in manifest.files):
        raise Stop('workspace already contains the reserved offline acceptance fixture path')
    session = sessions.create(
        state_root,
        args.sandbox,
        _offline_acceptance_remote(workspace),
        manifest,
        sandbox_id=_OFFLINE_ACCEPTANCE_SANDBOX_ID,
    )
    fixture_guest = session.directory / _OFFLINE_ACCEPTANCE_GUEST
    workspaces.materialize(workspace, fixture_guest, manifest)
    marker = fixture_guest / _OFFLINE_ACCEPTANCE_CHANGE
    descriptor = os.open(
        marker,
        os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, 'O_NOFOLLOW', 0),
        0o600,
    )
    with os.fdopen(descriptor, 'wb') as stream:
        _ = stream.write(_OFFLINE_ACCEPTANCE_CONTENT)
    print(
        f'OC2_OFFLINE_ACCEPTANCE_LAUNCHED: sandbox={args.sandbox} '
        f'session={session.session_id} fixture={fixture_guest}',
    )
    return 0


def main(argv: list[str] | None = None) -> int:
    effective_argv = argv if argv is not None else sys.argv[1:]
    if any(argument == '--slice-b' or argument.startswith('--slice-b=')
           for argument in effective_argv):
        print('OC2_STOP: SLICE_B_LIVE_NOT_ACCEPTED', file=sys.stderr)
        return 1

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument('--version', action='version', version=f'oc2 launcher 1.0; OpenCode v{VERSION}')
    p.add_argument('--repo-root', type=pathlib.Path, default=REPO_ROOT)
    p.add_argument('--workspace', type=pathlib.Path, default=pathlib.Path.cwd(),
                   help='host project directory (default: current directory)')
    p.add_argument('--sandbox')
    p.add_argument('--state-root', type=pathlib.Path,
                   default=pathlib.Path.home() / '.local' / 'share' / 'oc2' / 'sessions')
    p.add_argument('--sbx-user', default=getpass.getuser(),
                   help=argparse.SUPPRESS)
    p.add_argument(
        '--offline-acceptance-fixture', action='store_true',
        help='run a provider- and Sandbox-disconnected Session fixture acceptance flow',
    )
    p.add_argument(
        '--sandbox-acceptance-no-provider', action='store_true',
        help='run a real Sandbox lifecycle acceptance without Provider, OAuth, or TUI',
    )
    session_group = p.add_mutually_exclusive_group()
    session_group.add_argument('--collect', action='store_true',
                               help='collect Guest changes for review; do not apply them')
    session_group.add_argument('--apply', action='store_true',
                               help='explicitly apply previously collected Guest changes')
    p.add_argument('--allow-deletions', action='store_true',
                   help='also approve deleting Host files during --apply')
    p.add_argument('--dry-run', action='store_true', help='show planned actions without calling sbx')
    p.add_argument('--prepare-only', action='store_true',
                   help='prepare config without launching OpenCode')
    p.add_argument('--verification-only', action='store_true',
                   help='prepare the fixed Plugin/MCP Runtime without launching OpenCode')
    p.add_argument('--phase4-plugins', action='store_true',
                   help='prepare a separate Runtime with the pinned Akane/Sibyl Plugins')
    p.add_argument('--plugin-dir', type=pathlib.Path,
                   help='clean local Git checkout for the pinned Superpowers Plugin')
    p.add_argument('--akane-artifact', type=pathlib.Path)
    p.add_argument('--sibyl-artifact', type=pathlib.Path)
    p.add_argument('--provision-artifacts', action='store_true',
                   help='verify and cache the APM-pinned OC2 Plugins for normal launches')
    p.add_argument('--superpowers-checkout', type=pathlib.Path,
                   help='clean APM-locked Superpowers source checkout for provisioning')
    p.add_argument('--allow-paid-inference', action='store_true',
                   help='authorize external inference for this interactive launch')
    p.add_argument('--use-cloudflare-ai-gateway', action='store_true',
                   help='enable Cloudflare AI Gateway and provision its Sandbox credential')
    p.add_argument('--use-host-broker', action='store_true',
                   help='explicit opt-in: use the Host Broker (m1/m2 limited contract) '
                        'instead of any direct provider')
    p.add_argument('--host-broker-app-name',
                   help='required dedicated Docker Sandboxes daemon name for Host Broker mode')
    p.add_argument('--host-broker-url', help='https://host.docker.internal:<port>/v1')
    p.add_argument('--host-broker-ca-cert', type=pathlib.Path,
                   help='public CA certificate used to verify the Host Broker TLS connection')
    p.add_argument('--host-broker-mode', help='m1 (no tools) or m2 (Guest read_file only)')
    p.add_argument('--host-broker-sandbox-label',
                   help='Broker --sandbox-label; must equal --sandbox')
    p.add_argument('--host-broker-capability-fd', type=int,
                   help='inherited pipe/socket fd (3-1023) carrying the one-shot capability')
    p.add_argument('--host-broker-artifacts', type=pathlib.Path,
                   help='trusted local oc-cf-aig-subscription checkout (never fetched)')
    p.add_argument('--host-broker-cli-archive', type=pathlib.Path,
                   help='local verified OpenCode archive in ~/.cache/oc2/cli-archives '
                        '(Host Broker only)')
    p.add_argument('--host-broker-prompt',
                   help='non-interactive prompt for `opencode run`; the TUI is not offered')
    p.add_argument('--host-broker-fixture-root',
                   help='m2 only: fixture path relative to the Runtime, '
                        'fixtures or fixtures/<name>')
    p.add_argument('--host-broker-cleanup-only', action='store_true',
                   help='cleanup Task-owned Host Broker resources from the systemd ExecStopPost')
    args = p.parse_args(effective_argv)
    workspace_explicit = any(
        argument == '--workspace' or argument.startswith('--workspace=')
        for argument in effective_argv
    )
    if args.sandbox is None:
        args.sandbox = (
            _SANDBOX_ACCEPTANCE_NAME if args.sandbox_acceptance_no_provider else 'oc2-v2'
        )
    oc2_workspace = importlib.import_module('oc2_workspace')

    try:
        if args.offline_acceptance_fixture and args.sandbox_acceptance_no_provider:
            raise Stop('offline and real Sandbox acceptance modes are mutually exclusive')
        if args.offline_acceptance_fixture:
            return _offline_acceptance_action(args, args.workspace, args.state_root)
        if args.sandbox_acceptance_no_provider:
            return _sandbox_acceptance_action(
                args, args.workspace, args.state_root,
                workspace_explicit=workspace_explicit,
            )
        if args.allow_deletions and not args.apply:
            raise Stop('--allow-deletions requires --apply')
        if args.collect or args.apply:
            if (args.dry_run or args.prepare_only or args.verification_only
                    or args.phase4_plugins or args.provision_artifacts
                    or args.allow_paid_inference or args.use_cloudflare_ai_gateway
                    or args.use_host_broker or args.host_broker_cleanup_only
                    ):
                raise Stop('Session actions cannot be combined with launch options')
            workspace = args.workspace
            if workspace.is_symlink():
                raise Stop('workspace root must not be a symlink')
            workspace = workspace.resolve(strict=True)
            if not workspace.is_dir():
                raise Stop('workspace is not a directory')
            return _session_action(
                args, workspace, args.state_root, collect=args.collect,
            )
        if args.host_broker_cleanup_only:
            if args.dry_run:
                raise HostBrokerCleanupPartial(
                    'Cleanup-only mode cannot be combined with --dry-run')
            cleanup_options = (
                args.use_host_broker, args.host_broker_app_name,
                args.sandbox != 'oc2-v2', args.allow_paid_inference,
                args.use_cloudflare_ai_gateway, args.prepare_only,
                args.verification_only, args.phase4_plugins, args.provision_artifacts,
                args.host_broker_url, args.host_broker_ca_cert,
                args.host_broker_mode, args.host_broker_sandbox_label,
                args.host_broker_capability_fd, args.host_broker_artifacts,
                args.host_broker_cli_archive, args.host_broker_prompt,
                args.host_broker_fixture_root,
            )
            if any(cleanup_options):
                raise HostBrokerCleanupPartial(
                    'Cleanup-only mode cannot be combined with launch or credential options')
            return _cleanup_host_broker_from_unit()

        broker_selection: oc2_host_broker.HostBrokerSelection | None = None
        broker_ca_certificate: oc2_host_broker.BrokerCaCertificate | None = None
        broker_options = (
            args.host_broker_app_name, args.host_broker_url,
            args.host_broker_mode, args.host_broker_sandbox_label,
            args.host_broker_capability_fd, args.host_broker_fixture_root,
            args.host_broker_artifacts, args.host_broker_cli_archive,
            args.host_broker_prompt, args.host_broker_ca_cert,
        )
        if args.use_host_broker:
            if (args.prepare_only or args.verification_only or args.phase4_plugins
                    or args.provision_artifacts or args.use_cloudflare_ai_gateway
                    or args.allow_paid_inference):
                raise Stop('--use-host-broker cannot be combined with other Runtime, '
                           'credential, or inference modes')
            try:
                oc2_network_gate.validate_app_name(args.host_broker_app_name)
            except oc2_network_gate.NetworkGateError as exc:
                raise Stop(str(exc)) from exc
            if args.host_broker_cli_archive is None:
                raise Stop('--host-broker-cli-archive is required with --use-host-broker')
            if not args.host_broker_cli_archive.is_absolute():
                raise Stop('--host-broker-cli-archive must be an absolute path')
            if oc2_host_broker.CAPABILITY_ENV in os.environ:
                raise Stop(oc2_host_broker.CAPABILITY_ENV
                           + ' must not be set; the capability is read from a pipe fd only')
            if args.host_broker_ca_cert is None:
                raise Stop('--host-broker-ca-cert is required with --use-host-broker')
            broker_ca_certificate = oc2_host_broker.load_broker_ca(args.host_broker_ca_cert)
            broker_selection = oc2_host_broker.build_selection(
                url=args.host_broker_url,
                mode=args.host_broker_mode,
                sandbox_label=args.host_broker_sandbox_label,
                capability_fd=args.host_broker_capability_fd,
                broker_ca_sha256=broker_ca_certificate.sha256,
                fixture_rel=args.host_broker_fixture_root,
            )
            if broker_selection.sandbox_label != args.sandbox:
                raise Stop('Host Broker sandbox label does not match --sandbox')
            oc2_host_broker_runtime.validate_prompt(args.host_broker_prompt)
        elif any(option is not None for option in broker_options):
            raise Stop('--host-broker-* options require --use-host-broker')
        if args.phase4_plugins:
            if args.verification_only:
                raise Stop('--phase4-plugins replaces --verification-only')
            if not args.prepare_only:
                raise Stop('--phase4-plugins requires --prepare-only')
            if args.plugin_dir is None or args.akane_artifact is None or args.sibyl_artifact is None:
                raise Stop('--phase4-plugins requires --plugin-dir, --akane-artifact and --sibyl-artifact')
            if args.use_cloudflare_ai_gateway or args.allow_paid_inference:
                raise Stop('Phase 4 verification does not permit provider credentials or inference')
            if (not NAME_RE.fullmatch(args.sandbox)
                    or not args.sandbox.startswith('oc2-phase4-')):
                raise Stop('--phase4-plugins requires a dedicated oc2-phase4-* Sandbox name')
        elif ((args.akane_artifact is not None or args.sibyl_artifact is not None)
              and not args.provision_artifacts):
            raise Stop('plugin artifacts are only valid with --phase4-plugins')
        if args.provision_artifacts:
            if (args.verification_only or args.phase4_plugins or args.use_cloudflare_ai_gateway
                    or args.allow_paid_inference):
                raise Stop('artifact provisioning cannot include Runtime, credential, or inference modes')
            if (args.superpowers_checkout is None or args.akane_artifact is None
                    or args.sibyl_artifact is None):
                raise Stop('--provision-artifacts requires the pinned Superpowers, Akane, and Sibyl inputs')
        elif args.superpowers_checkout is not None:
            raise Stop('--superpowers-checkout is only valid with --provision-artifacts')
        if args.verification_only:
            if not args.prepare_only:
                raise Stop('--verification-only requires --prepare-only')
            if args.plugin_dir is None:
                raise Stop('--verification-only requires --plugin-dir')
            if args.use_cloudflare_ai_gateway or args.allow_paid_inference:
                raise Stop('verification mode does not permit provider credentials or inference')
        elif args.plugin_dir is not None and not args.phase4_plugins:
            raise Stop('--plugin-dir is only valid with --verification-only')
        if args.dry_run:
            if args.provision_artifacts:
                print('OC2 PLAN: would verify fixed Superpowers, Akane, and Sibyl source identities')
                print('OC2 PLAN: no artifact files written and no Sandbox commands executed')
                return 0
            if args.phase4_plugins:
                if (not NAME_RE.fullmatch(args.sandbox)
                        or not args.sandbox.startswith('oc2-phase4-')):
                    raise Stop('invalid Phase 4 Sandbox name')
                print('OC2 PLAN: Phase 4 Akane/Sibyl Runtime in existing Sandbox=' + args.sandbox)
                print('OC2 PLAN: verify both package artifacts against apm.yml SHA-512 pins')
                print('OC2 PLAN: no Sandbox creation, credential provisioning, inference, or TUI launch')
                print('OC2 PLAN: no Sandbox commands executed')
                return 0
            if args.verification_only:
                if not NAME_RE.fullmatch(args.sandbox):
                    raise Stop('invalid Sandbox name')
                print('OC2 PLAN: verification-only Sandbox=' + args.sandbox)
                print('OC2 PLAN: require an existing compatible mountless Sandbox and pinned CLI')
                print('OC2 PLAN: verify the pinned local Superpowers Git checkout')
                print('OC2 PLAN: select pinned Superpowers Git package and oc2-status MCP')
                print('OC2 PLAN: no Sandbox creation, credential provisioning, CLI install, or TUI launch')
                print('OC2 PLAN: no Sandbox commands executed')
                return 0
            workspace = args.workspace.resolve(strict=True)
            if not workspace.is_dir():
                raise Stop('workspace is not a directory')
            if not NAME_RE.fullmatch(args.sandbox):
                raise Stop('invalid Sandbox name')
            print('OC2 PLAN: mountless shell Sandbox=' + args.sandbox)
            if broker_selection is not None:
                print('OC2 PLAN: explicit Host Broker provider=' + broker_selection.provider
                      + ' model=' + broker_selection.model
                      + ' mode=' + broker_selection.mode
                      + ' url=' + broker_selection.url)
                print('OC2 PLAN: capability via pipe fd -> stdin only; non-interactive '
                      '`opencode run` (no TTY); no direct provider, OAuth bootstrap, '
                      'credential Mixin, or Cloudflare Gateway credential; no fallback')
                print('OC2 PLAN: Broker-only Config; verified Guest artifacts '
                      'from a trusted local checkout (no fetch/install)')
            print('OC2 PLAN: workspace=' + str(workspace))
            print('OC2 PLAN: transfer only the verified Workspace Snapshot; no .git or OpenCode project config')
            if broker_selection is not None:
                print('OC2 PLAN: verify the fixed local archive and SHA-256 pin; no HTTPS download')
                print('OC2 PLAN: pass the network gate, then copy the verified CLI directly into the Guest')
            else:
                print('OC2 PLAN: Host-side verification, then stage the verified CLI in the Sandbox Kit')
                print(
                    f'OC2 PLAN: download and SHA-256 verify @opencode/cli@{VERSION} on the Host; '
                    'bake it into the Sandbox Kit at /opt/oc2/bin/opencode'
                )
            dry_repo = args.repo_root.resolve(strict=True)
            if not (dry_repo / 'apm.yml').is_file():
                raise Stop('dotfiles-ai apm.yml not found')
            dry_native = parse_apm_native(
                (dry_repo / 'apm.yml').read_bytes(),
            )
            if dry_native.unified_runtime:
                print('OC2 PLAN: APM Unified Provider, Native Agents, selected assets, Plugins, and MCP')
                print('OC2 PLAN: reuse only locally provisioned pinned artifacts; no runtime network install')
            else:
                print('OC2 PLAN: no Plugins or MCP selected by the APM runtime contract')
            print('OC2 PLAN: no Sandbox commands executed')
            return 0
        repo = args.repo_root.resolve(strict=True)
        if not (repo / 'apm.yml').is_file():
            raise Stop('dotfiles-ai apm.yml not found')
        if args.provision_artifacts:
            from sandbox.scripts.oc2_artifacts import ProvisionInputs, provision_artifacts

            superpowers_checkout = args.superpowers_checkout
            akane_artifact = args.akane_artifact
            sibyl_artifact = args.sibyl_artifact
            if (not isinstance(superpowers_checkout, pathlib.Path)
                    or not isinstance(akane_artifact, pathlib.Path)
                    or not isinstance(sibyl_artifact, pathlib.Path)):
                raise Stop('artifact provisioning inputs are incomplete')
            paths = provision_artifacts(ProvisionInputs(
                repo, superpowers_checkout, akane_artifact, sibyl_artifact,
            ))
            print('OC2_ARTIFACTS_PROVISIONED: ' + str(paths.root))
            return 0
        if args.phase4_plugins:
            plugin_dir = args.plugin_dir
            akane_artifact = args.akane_artifact
            sibyl_artifact = args.sibyl_artifact
            if (not isinstance(plugin_dir, pathlib.Path)
                    or not isinstance(akane_artifact, pathlib.Path)
                    or not isinstance(sibyl_artifact, pathlib.Path)):
                raise Stop('Phase 4 artifact paths are incomplete')
            prepare_phase4_runtime(
                repo,
                Phase4RuntimeRequest(
                    args.sandbox,
                    plugin_dir,
                    Phase4ArtifactPaths(akane_artifact, sibyl_artifact),
                ),
            )
            return 0
        if args.verification_only:
            plugin_dir = args.plugin_dir
            if not isinstance(plugin_dir, pathlib.Path):
                raise Stop('verification Plugin checkout is missing')
            prepare_verification_runtime(repo, args.sandbox, plugin_dir)
            return 0
        if args.prepare_only:
            with tempfile.TemporaryDirectory(prefix='oc2-v2-config-') as temporary:
                export_v2_config(repo, pathlib.Path(temporary) / 'export')
            print('OC2_PREPARED_ONLY: APM V2 config verified; no Sandbox commands executed')
            return 0

        workspace = args.workspace
        if workspace.is_symlink():
            raise Stop('workspace root must not be a symlink')
        workspace = workspace.resolve(strict=True)
        if not workspace.is_dir():
            raise Stop('workspace is not a directory')
        if not NAME_RE.fullmatch(args.sandbox):
            raise Stop('invalid Sandbox name')
        git_root = subprocess.run(
            ['git', '-C', str(workspace), 'rev-parse', '--show-toplevel'],
            capture_output=True, text=True, check=False, timeout=10,
        )
        if git_root.returncode != 0 or pathlib.Path(git_root.stdout.strip()) != workspace:
            raise Stop('workspace must be the root of a Git repository')
        profile_id = workspace_transfer_profile(workspace)
        workspace_profile = oc2_workspace.profile_by_id(profile_id)
        workspace_manifest = oc2_workspace.snapshot(
            workspace, profile=workspace_profile,
        )
        if broker_selection is not None:
            if broker_ca_certificate is None:
                raise Stop('Host Broker CA certificate is unavailable')
            return _run_host_broker(
                args, workspace_manifest, broker_selection, broker_ca_certificate,
            )
        sessions = importlib.import_module('oc2_session')
        saved_session = sessions.load_if_exists(args.state_root, workspace)
        with tempfile.TemporaryDirectory(prefix='oc2-v2-config-') as temporary:
            temporary_path = pathlib.Path(temporary)
            bundle = temporary_path / 'export'
            config_file = export_v2_config(repo, bundle)
            from oc2_assets import (
                build as build_assets,
                build_phase4_plugins,
                export_superpowers_tree,
                write_new as write_asset_new,
            )

            native_config = parse_apm_native(
                (repo / 'apm.yml').read_bytes(), require_oc2_assets=True,
            )
            unified_runtime = native_config.unified_runtime
            phase4_asset_file: pathlib.Path | None = None
            phase4_assets_sha: str | None = None
            superpowers_source: pathlib.Path | None = None
            if unified_runtime:
                from sandbox.scripts.oc2_artifacts import artifact_paths

                artifacts = artifact_paths()
                if not all(path.exists() for path in (
                    artifacts.superpowers, artifacts.akane, artifacts.sibyl,
                )):
                    raise Stop(
                        'pinned OC2 artifacts are not provisioned; run '
                        '--provision-artifacts once before launching'
                    )
                asset_raw, asset_sha = build_assets(
                    repo, plugin_dir=artifacts.superpowers,
                )
                superpowers_source = temporary_path / 'verification-superpowers'
                export_superpowers_tree(repo, artifacts.superpowers, superpowers_source)
                phase4_assets_raw, phase4_assets_sha = build_phase4_plugins(
                    repo, (artifacts.akane, artifacts.sibyl), explicit_opt_in=True,
                )
                phase4_asset_file = temporary_path / 'phase4-plugins.json'
                write_asset_new(phase4_asset_file, phase4_assets_raw)
            else:
                asset_raw, asset_sha = build_assets(repo)
            asset_payload = json.loads(asset_raw)
            asset_file = temporary_path / 'assets.json'
            asset_file.write_bytes(asset_raw)
            configure_cloudflare_provider(
                config_file,
                include_cloudflare=args.use_cloudflare_ai_gateway,
            )
            config_sha: str | None = None
            runtime_sha: str | None = None
            if unified_runtime:
                from sandbox.scripts.stage_opencode_v2 import verify_bundle
                exporter = importlib.import_module('prepare_opencode_v2')

                exporter.refresh_manifest(bundle)
                config_sha = verify_bundle(bundle, trusted_root=bundle.parent)
                generator_fingerprint = phase4_generator_fingerprint((
                    HERE / 'oc2_guest.py',
                    HERE / 'oc2_agent_native.py',
                    HERE / 'oc2_identity.py',
                    HERE / 'oc2_phase4_policy.py',
                ))
                if phase4_assets_sha is None:
                    raise Stop('unified Runtime is missing its Phase 4 asset identity')
                runtime_sha = unified_runtime_identity_sha256(Phase4RuntimeIdentity(
                    config_sha, asset_sha, phase4_assets_sha, generator_fingerprint,
                ))
            if (requires_external_inference(config_file)
                    and not args.allow_paid_inference):
                raise Stop('external inference requires --allow-paid-inference')
            cloudflare = cloudflare_gateway_runtime(
                config_file,
                os.environ.get('OC_CF_ACCOUNT_ID'),
                os.environ.get('OC_CF_GATEWAY_ID'),
            )
            if not shutil.which('sbx'):
                raise Stop('Docker Sandboxes CLI was not found')
            runner = Runner(getpass.getuser())
            sandbox_version = runner.sbx('version', capture=True).strip()
            if re.search(r'\bv\d+\.\d+\.\d+\b', sandbox_version) is None:
                raise Stop('could not verify Docker Sandboxes version')
            create_help = runner.sbx('create', '--help', capture=True)
            if '--kit' not in create_help:
                raise Stop('installed Docker Sandboxes CLI does not support credential Mixins')
            if '--pull' not in create_help:
                raise Stop('installed Docker Sandboxes CLI does not support pull prevention')
            image_identity = resolve_sbx_native_workload_image_identity(runner)
            print('OC2_DOCKER_SANDBOXES: ' + sandbox_version)
            existing = {line.strip() for line in runner.sbx('ls', '-q', capture=True).splitlines()}
            resume_session = None
            new_generation = False
            sandbox_id: str | None = None
            assembled_identity: SbxAssembledImageIdentity | None = None
            if args.sandbox in existing:
                if saved_session is None or saved_session.sandbox != args.sandbox:
                    raise Stop(
                        'Sandbox name already exists without a matching Session; '
                        'refusing to reuse or rebuild it',
                    )
                if (saved_session.sandbox_acceptance_no_provider
                        or not _session_matches_sbx_image_identity(
                            saved_session, image_identity,
                        )):
                    raise Stop('saved Session SBX image identity mismatch; refusing reuse')
                observed_id = verified_sandbox_id(runner, args.sandbox)
                if observed_id != saved_session.sandbox_id:
                    raise Stop('Sandbox identity mismatch; refusing reuse')
                sandbox_id = observed_id
                assembled_identity = verify_sbx_native_sandbox_image_identity(
                    runner, args.sandbox, image_identity, observed_id,
                )
                if not _session_matches_sbx_assembled_image_identity(
                    saved_session, assembled_identity,
                ):
                    raise Stop('saved Session assembled Image identity mismatch')
                if saved_session.applied:
                    new_generation = True
                    if cli_path(runner, args.sandbox) is None:
                        raise Stop('verified Sandbox has no pinned OpenCode CLI')
                else:
                    if runner.directory_status(args.sandbox, saved_session.remote) != 10:
                        raise Stop('recorded Guest workspace is missing or unsafe')
                    resume_session = saved_session
            elif saved_session is not None:
                raise Stop('recorded Sandbox is unavailable; refusing automatic recreation')
            else:
                mixin_name = 'oc2-credentials-' + secrets.token_hex(6)
                print('OC2: verifying official OpenCode v2.2.5 Linux x64 artifact')
                with tempfile.TemporaryDirectory(prefix='oc2-cli-artifact-') as artifact_temporary:
                    cli_binary = download_verified_cli(pathlib.Path(artifact_temporary))
                    print('OC2_CLI_ARTIFACT_VERIFIED: v2.2.5 sha256=' + CLI_ASSET_SHA256)
                    print('OC2: creating mountless shell Sandbox ' + args.sandbox)
                    with tempfile.TemporaryDirectory(prefix='oc2-kits-') as kits_temporary:
                        kits_root = pathlib.Path(kits_temporary)
                        credential_mixin = kits_root / 'oc2-credentials'
                        cli_mixin = kits_root / 'oc2-opencode-cli'
                        credential_mixin.mkdir()
                        cli_mixin.mkdir()
                        credential_spec = credential_mixin / 'spec.yaml'
                        credential_spec.write_bytes(credential_mixin_spec(mixin_name))
                        os.chmod(credential_spec, 0o600)
                        cli_spec = cli_mixin / 'spec.yaml'
                        cli_spec.write_bytes(opencode_cli_mixin_spec())
                        os.chmod(cli_spec, 0o600)
                        staged_cli = cli_mixin / 'opencode'
                        shutil.copyfile(cli_binary, staged_cli)
                        os.chmod(staged_cli, 0o600)
                        runner.sbx(*mountless_create_args(
                            args.sandbox, credential_mixin, cli_mixin,
                            image_identity=image_identity,
                        ))
                        sandbox_id = verified_sandbox_id(runner, args.sandbox)
                        assembled_identity = verify_sbx_native_sandbox_image_identity(
                            runner, args.sandbox, image_identity, sandbox_id,
                        )
            if cloudflare is not None:
                credential_scope = ensure_cloudflare_credential(
                    runner,
                    args.sandbox,
                    interactive=sys.stdin.isatty(),
                )
                print('OC2_CLOUDFLARE_CREDENTIAL: available (' + credential_scope + ' scope)')
            cli = cli_path(runner, args.sandbox) if resume_session is not None or new_generation \
                else provision_cli(runner, args.sandbox)
            if cli is None:
                raise Stop('pinned OpenCode CLI is unavailable in the verified Sandbox')
            if resume_session is not None:
                workdir = resume_session.remote
            else:
                snapshot_path = temporary_path / 'workspace-snapshot'
                workdir = transfer_workspace(
                    runner, args.sandbox, snapshot_path, workspace_manifest, runner.user,
                )
                if sandbox_id is None:
                    raise Stop('SBX_IDENTITY_MISSING: verified Sandbox ID is unavailable')
                if assembled_identity is None:
                    raise Stop('SBX_IDENTITY_MISSING: assembled Image evidence is unavailable')
                sessions.create(
                    args.state_root,
                    args.sandbox,
                    workdir,
                    workspace_manifest,
                    sandbox_id=sandbox_id,
                    create_image_reference=image_identity.create_image_reference,
                    requested_kit_reference=image_identity.requested_kit_reference,
                    resolved_kit_digest=image_identity.resolved_kit_digest,
                    observed_sandbox_id=assembled_identity.sandbox_id,
                    assembled_image_reference=(
                        assembled_identity.assembled_image_reference
                    ),
                    observed_assembled_image_digest=(
                        assembled_identity.observed_assembled_image_digest
                    ),
                    observed_kit_references=(
                        assembled_identity.observed_kit_references
                    ),
                    image_evidence_source=(
                        image_identity.evidence_source + '; '
                        + assembled_identity.evidence_source
                    ),
                    image_verification_status=assembled_identity.verification_status,
                    sandbox_acceptance_no_provider=False,
                )
            if runtime_sha is None:
                runtime_sha = hashlib.sha256(
                    (str(workspace) + '\0' + VERSION + '\0' + asset_sha).encode(),
                ).hexdigest()
            if not unified_runtime:
                config = json.loads(config_file.read_text(encoding='utf-8'))
                config['instructions'] = [
                    f'{ROOT}/runtime/{runtime_sha[:16]}/{name}'
                    for name in sorted(asset_payload['files'])
                    if name == 'config/opencode/AGENTS.md'
                    or name.startswith('config/opencode/rules/')
                ]
                config_file.write_text(
                    json.dumps(config, ensure_ascii=False, indent=2) + '\n', encoding='utf-8',
                )
            print(f'OC2_READY: sandbox={args.sandbox} opencode=v{VERSION}')
            launch_request = SandboxLaunch(
                args.sandbox, runtime_sha, cli, workdir, config_file,
                cloudflare, asset_file, asset_sha,
                bundle if unified_runtime else None, config_sha,
                phase4_asset_file, phase4_assets_sha,
                superpowers_source,
            )
            launch(runner, launch_request)
            return 0
    except HostBrokerCleanupPartial as exc:
        print('OC2_PARTIAL: ' + str(exc), file=sys.stderr)
        return 2
    except (Stop, OSError, ValueError, subprocess.TimeoutExpired,
            oc2_workspace.WorkspaceError, oc2_host_broker.HostBrokerError) as exc:
        print('OC2_STOP: ' + str(exc), file=sys.stderr)
        return 1


if __name__ == '__main__':
    raise SystemExit(main())
