#!/usr/bin/env python3
"""Persist local OC2 transfer receipts without storing credentials."""
from __future__ import annotations

import hashlib
import json
import os
import pathlib
import re
import stat
from dataclasses import dataclass
import uuid

from oc2_workspace import Manifest, WorkspaceError, decode_manifest

MAX_RECEIPT_BYTES = 16 * 1024
_SANDBOX_ID = re.compile(
    r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z',
)
_SESSION_ID = re.compile(
    r'[0-9a-f]{8}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{4}-[0-9a-f]{12}\Z',
)
_GENERATION_DIR = re.compile(r'g([0-9]{8})-([0-9a-f-]{36})\Z')
_IMAGE_REFERENCE = re.compile(r'[A-Za-z0-9][A-Za-z0-9._:/@-]{0,320}\Z')
_IMAGE_IDENTITY = re.compile(r'sha256:[0-9a-f]{64}\Z')
_KIT_REPOSITORY_DIGEST = re.compile(
    r'[A-Za-z0-9][A-Za-z0-9._:/-]{0,255}@sha256:[0-9a-f]{64}\Z',
)
_IMAGE_PLATFORM = re.compile(r'[A-Za-z0-9][A-Za-z0-9._/-]{0,63}\Z')
_IMAGE_PROOF_FIELDS = {
    'requested_image_tag',
    'expected_kit_digest',
    'observed_runtime_image_identity',
    'image_platform',
    'image_evidence_source',
    'image_verification_status',
}
_SBX_IMAGE_PROOF_FIELDS = {
    'create_image_reference',
    'requested_kit_reference',
    'resolved_kit_digest',
    'observed_sandbox_id',
    'assembled_image_reference',
    'observed_assembled_image_digest',
    'observed_kit_references',
    'image_evidence_source',
    'image_verification_status',
}
_ACCEPTANCE_MODE_FIELD = 'sandbox_acceptance_no_provider'


@dataclass(frozen=True, slots=True)
class Session:
    directory: pathlib.Path
    sandbox: str
    sandbox_id: str
    remote: str
    manifest: Manifest
    collected: bool
    applied: bool
    session_id: str
    generation: int
    image_reference: str | None = None
    image_identity: str | None = None
    requested_image_tag: str | None = None
    expected_kit_digest: str | None = None
    observed_runtime_image_identity: str | None = None
    image_platform: str | None = None
    image_evidence_source: str | None = None
    image_verification_status: str | None = None
    sandbox_acceptance_no_provider: bool = False
    create_image_reference: str | None = None
    requested_kit_reference: str | None = None
    resolved_kit_digest: str | None = None
    observed_sandbox_id: str | None = None
    assembled_image_reference: str | None = None
    observed_assembled_image_digest: str | None = None
    observed_kit_references: tuple[str, ...] | None = None

    @property
    def has_verified_sbx_image_identity(self) -> bool:
        try:
            _validate_sbx_image_proof(
                sandbox_id=self.sandbox_id,
                create_image_reference=self.create_image_reference,
                requested_kit_reference=self.requested_kit_reference,
                resolved_kit_digest=self.resolved_kit_digest,
                observed_sandbox_id=self.observed_sandbox_id,
                assembled_image_reference=self.assembled_image_reference,
                observed_assembled_image_digest=self.observed_assembled_image_digest,
                observed_kit_references=self.observed_kit_references,
                image_evidence_source=self.image_evidence_source,
                image_verification_status=self.image_verification_status,
            )
        except WorkspaceError:
            return False
        return True


def session_directory(state_root: pathlib.Path, workspace: pathlib.Path) -> pathlib.Path:
    root = workspace.resolve(strict=True)
    state = state_root.expanduser().absolute()
    if state.is_relative_to(root) or state == root:
        raise WorkspaceError('OC2 state directory must be outside the project workspace')
    for parent in (state, *state.parents):
        if parent.is_symlink():
            raise WorkspaceError('OC2 state path contains a symlink')
    state.mkdir(parents=True, exist_ok=True, mode=0o700)
    os.chmod(state, 0o700)
    key = hashlib.sha256(os.fsencode(root)).hexdigest()[:32]
    return state / key


def workspace_identity(workspace: pathlib.Path) -> str:
    return hashlib.sha256(os.fsencode(workspace.resolve(strict=True))).hexdigest()


def create(state_root: pathlib.Path, sandbox: str, remote: str,
           manifest: Manifest, *, sandbox_id: str,
           image_reference: str | None = None,
           image_identity: str | None = None,
           requested_image_tag: str | None = None,
           expected_kit_digest: str | None = None,
           observed_runtime_image_identity: str | None = None,
           image_platform: str | None = None,
           image_evidence_source: str | None = None,
           image_verification_status: str | None = None,
           create_image_reference: str | None = None,
           requested_kit_reference: str | None = None,
           resolved_kit_digest: str | None = None,
           observed_sandbox_id: str | None = None,
           assembled_image_reference: str | None = None,
           observed_assembled_image_digest: str | None = None,
           observed_kit_references: tuple[str, ...] | list[str] | None = None,
           sandbox_acceptance_no_provider: bool = False) -> Session:
    if (not isinstance(sandbox, str)
            or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,61}[A-Za-z0-9]', sandbox) is None
            or not isinstance(sandbox_id, str) or _SANDBOX_ID.fullmatch(sandbox_id) is None):
        raise WorkspaceError('OC2 Sandbox identifier is invalid')
    if (image_reference is None) != (image_identity is None):
        raise WorkspaceError('OC2 image reference and identity must be recorded together')
    if image_reference is not None and (
        not isinstance(image_reference, str)
        or _IMAGE_REFERENCE.fullmatch(image_reference) is None
        or not isinstance(image_identity, str)
        or _IMAGE_IDENTITY.fullmatch(image_identity) is None
    ):
        raise WorkspaceError('OC2 image identity is invalid')
    image_proof_values = (
        requested_image_tag,
        expected_kit_digest,
        observed_runtime_image_identity,
        image_platform,
        image_evidence_source,
        image_verification_status,
    )
    legacy_image_proof_values = (
        requested_image_tag,
        expected_kit_digest,
        observed_runtime_image_identity,
        image_platform,
    )
    if any(value is not None for value in legacy_image_proof_values):
        if not all(value is not None for value in image_proof_values):
            raise WorkspaceError('OC2 SBX image verification evidence is incomplete')
        if (
            image_reference != expected_kit_digest
            or image_identity != observed_runtime_image_identity
            or not isinstance(requested_image_tag, str)
            or _IMAGE_REFERENCE.fullmatch(requested_image_tag) is None
            or not isinstance(expected_kit_digest, str)
            or _KIT_REPOSITORY_DIGEST.fullmatch(expected_kit_digest) is None
            or not isinstance(observed_runtime_image_identity, str)
            or _IMAGE_IDENTITY.fullmatch(observed_runtime_image_identity) is None
            or not isinstance(image_platform, str)
            or _IMAGE_PLATFORM.fullmatch(image_platform) is None
            or not isinstance(image_evidence_source, str)
            or not image_evidence_source.strip()
            or len(image_evidence_source) > 512
            or image_verification_status != 'VERIFIED'
        ):
            raise WorkspaceError('OC2 SBX image verification evidence is invalid')
    sbx_image_proof_values = (
        create_image_reference,
        requested_kit_reference,
        resolved_kit_digest,
        observed_sandbox_id,
        assembled_image_reference,
        observed_assembled_image_digest,
        observed_kit_references,
        image_evidence_source,
        image_verification_status,
    )
    sbx_image_identity_values = sbx_image_proof_values[:7]
    if any(value is not None for value in sbx_image_identity_values):
        if (
            image_reference is not None
            or image_identity is not None
            or any(value is not None for value in legacy_image_proof_values)
        ):
            raise WorkspaceError('OC2 Session cannot mix legacy and SBX image evidence')
        _validate_sbx_image_proof(
            sandbox_id=sandbox_id,
            create_image_reference=create_image_reference,
            requested_kit_reference=requested_kit_reference,
            resolved_kit_digest=resolved_kit_digest,
            observed_sandbox_id=observed_sandbox_id,
            assembled_image_reference=assembled_image_reference,
            observed_assembled_image_digest=observed_assembled_image_digest,
            observed_kit_references=observed_kit_references,
            image_evidence_source=image_evidence_source,
            image_verification_status=image_verification_status,
        )
    if type(sandbox_acceptance_no_provider) is not bool:
        raise WorkspaceError('OC2 Sandbox acceptance mode is invalid')
    if re.fullmatch(r'/home/agent/workspace/oc2/projects/[a-f0-9]{32}', remote) is None:
        raise WorkspaceError('OC2 Guest workspace path is invalid')
    root = pathlib.Path(manifest.root)
    if root.resolve(strict=True) != root:
        raise WorkspaceError('OC2 manifest Workspace identity is invalid')
    base = session_directory(state_root, root)
    if base.exists():
        _validate_private_directory(base)
    else:
        base.mkdir(mode=0o700)
    generations = base / 'generations'
    if generations.exists() or generations.is_symlink():
        _validate_private_directory(generations)
    else:
        generations.mkdir(mode=0o700)

    active_path = base / 'active.json'
    if active_path.exists() or active_path.is_symlink():
        previous = load(state_root, root)
        if not previous.applied:
            raise WorkspaceError('active OC2 Session has uncollected or unapplied changes')
    elif (base / 'receipt.json').exists() or (base / 'baseline.json').exists():
        # Read the old single-generation format, but never silently replace it.
        previous = _load_legacy(base, root)
        if not previous.applied:
            raise WorkspaceError('legacy OC2 Session requires explicit completion')

    highest = 0
    generation_sessions: list[Session] = []
    children = list(generations.iterdir())
    if children and not active_path.exists() and not active_path.is_symlink():
        raise WorkspaceError('OC2 generation evidence has no active pointer')
    for child in children:
        match = _GENERATION_DIR.fullmatch(child.name)
        if (match is None or int(match.group(1)) < 1
                or child.is_symlink() or not child.is_dir()):
            raise WorkspaceError('OC2 Session generation store contains an unknown entry')
        child_generation = int(match.group(1))
        child_session = _load_v3(child, root, match.group(2), child_generation)
        generation_sessions.append(child_session)
        highest = max(highest, child_generation)
    if generation_sessions:
        if previous.generation != highest:
            raise WorkspaceError('active OC2 Session is not the newest generation')
        if any(not item.applied for item in generation_sessions):
            raise WorkspaceError('prior OC2 Session generation is not fully applied')
    generation = highest + 1
    session_id = str(uuid.uuid4())
    directory = generations / f'g{generation:08d}-{session_id}'
    directory.mkdir(mode=0o700)
    receipt = {
        'schema': 'dotfiles-ai/oc2-session/v3',
        'workspace': str(root),
        'workspace_id': workspace_identity(root),
        'session_id': session_id,
        'generation': generation,
        'sandbox': sandbox,
        'sandbox_id': sandbox_id,
        'remote': remote,
        'manifest_sha256': hashlib.sha256(manifest.encode()).hexdigest(),
        'state': 'ACTIVE',
        'collected': False,
        'applied': False,
    }
    if image_reference is not None and image_identity is not None:
        receipt['image_reference'] = image_reference
        receipt['image_identity'] = image_identity
    if all(value is not None for value in image_proof_values):
        receipt.update({
            'requested_image_tag': requested_image_tag,
            'expected_kit_digest': expected_kit_digest,
            'observed_runtime_image_identity': observed_runtime_image_identity,
            'image_platform': image_platform,
            'image_evidence_source': image_evidence_source,
            'image_verification_status': image_verification_status,
        })
    if all(value is not None for value in sbx_image_proof_values):
        receipt.update({
            'create_image_reference': create_image_reference,
            'requested_kit_reference': requested_kit_reference,
            'resolved_kit_digest': resolved_kit_digest,
            'observed_sandbox_id': observed_sandbox_id,
            'assembled_image_reference': assembled_image_reference,
            'observed_assembled_image_digest': observed_assembled_image_digest,
            'observed_kit_references': list(observed_kit_references or ()),
            'image_evidence_source': image_evidence_source,
            'image_verification_status': image_verification_status,
        })
    if sandbox_acceptance_no_provider:
        receipt[_ACCEPTANCE_MODE_FIELD] = True
    _write_new(directory / 'baseline.json', manifest.encode())
    _write_new(directory / 'receipt.json', _encoded(receipt))
    pointer = {
        'schema': 'dotfiles-ai/oc2-session-active/v1',
        'session_id': session_id,
        'generation': generation,
    }
    pointer_temp = base / 'active.json.new'
    _write_new(pointer_temp, _encoded(pointer))
    os.replace(pointer_temp, active_path)
    return Session(
        directory, sandbox, sandbox_id, remote, manifest, False, False,
        session_id, generation, image_reference, image_identity,
        requested_image_tag, expected_kit_digest, observed_runtime_image_identity,
        image_platform, image_evidence_source, image_verification_status,
        sandbox_acceptance_no_provider,
        create_image_reference, requested_kit_reference, resolved_kit_digest,
        observed_sandbox_id, assembled_image_reference,
        observed_assembled_image_digest,
        None if observed_kit_references is None else tuple(observed_kit_references),
    )


def load(state_root: pathlib.Path, workspace: pathlib.Path) -> Session:
    base = session_directory(state_root, workspace)
    active_path = base / 'active.json'
    if active_path.exists() or active_path.is_symlink():
        _validate_private_directory(base)
        pointer = _decode_object(_read_regular(active_path), 'active Session pointer')
        if set(pointer) != {'schema', 'session_id', 'generation'} or \
                pointer['schema'] != 'dotfiles-ai/oc2-session-active/v1':
            raise WorkspaceError('OC2 active Session pointer schema is invalid')
        if (not isinstance(pointer['session_id'], str)
                or _SESSION_ID.fullmatch(pointer['session_id']) is None
                or type(pointer['generation']) is not int or pointer['generation'] < 1):
            raise WorkspaceError('OC2 active Session pointer identity is invalid')
        directory = base / 'generations' / (
            f"g{pointer['generation']:08d}-{pointer['session_id']}"
        )
        _validate_private_directory(base / 'generations')
        _validate_private_directory(directory)
        return _load_v3(directory, workspace, pointer['session_id'], pointer['generation'])
    return _load_legacy(base, workspace)


def load_if_exists(state_root: pathlib.Path, workspace: pathlib.Path) -> Session | None:
    base = session_directory(state_root, workspace)
    active = base / 'active.json'
    receipt = base / 'receipt.json'
    baseline = base / 'baseline.json'
    generations = base / 'generations'
    present = tuple(path.exists() or path.is_symlink() for path in (active, receipt, baseline))
    if (generations.exists() or generations.is_symlink()) and not present[0]:
        raise WorkspaceError('OC2 generation evidence has no active pointer')
    if not any(present):
        return None
    if active.exists() or active.is_symlink():
        return load(state_root, workspace)
    if present[1:] != (True, True):
        raise WorkspaceError('legacy OC2 Session artifacts are incomplete')
    return load(state_root, workspace)


def _load_v3(
    directory: pathlib.Path,
    workspace: pathlib.Path,
    expected_session_id: str,
    expected_generation: int,
) -> Session:
    receipt = _decode_object(_read_regular(directory / 'receipt.json'), 'Session receipt')
    expected = {
        'schema', 'workspace', 'workspace_id', 'session_id', 'generation',
        'sandbox', 'sandbox_id', 'remote', 'manifest_sha256', 'state',
        'collected', 'applied',
    }
    legacy_image_fields = {'image_reference', 'image_identity'}
    acceptance_mode_field = {_ACCEPTANCE_MODE_FIELD}
    allowed_fields = {
        frozenset(expected),
        frozenset(expected | acceptance_mode_field),
        frozenset(expected | legacy_image_fields),
        frozenset(expected | legacy_image_fields | acceptance_mode_field),
        frozenset(expected | legacy_image_fields | _IMAGE_PROOF_FIELDS),
        frozenset(
            expected | legacy_image_fields | _IMAGE_PROOF_FIELDS | acceptance_mode_field
        ),
        frozenset(expected | _SBX_IMAGE_PROOF_FIELDS),
        frozenset(
            expected | _SBX_IMAGE_PROOF_FIELDS | acceptance_mode_field
        ),
    }
    if (
        frozenset(receipt) not in allowed_fields
        or receipt.get('schema') != 'dotfiles-ai/oc2-session/v3'
    ):
        raise WorkspaceError('OC2 Session receipt schema is invalid')
    root = workspace.resolve(strict=True)
    if (type(receipt['generation']) is not int
            or not isinstance(receipt['workspace_id'], str)
            or receipt['workspace'] != str(root)
            or receipt['workspace_id'] != workspace_identity(root)
            or receipt['session_id'] != expected_session_id
            or receipt['generation'] != expected_generation):
        raise WorkspaceError('OC2 Session identity mismatch')
    manifest = _load_baseline(directory, root, receipt['manifest_sha256'])
    _validate_session_values(receipt, directory)
    return Session(
        directory, receipt['sandbox'], receipt['sandbox_id'], receipt['remote'],
        manifest, receipt['collected'], receipt['applied'],
        expected_session_id, expected_generation,
        receipt.get('image_reference'), receipt.get('image_identity'),
        receipt.get('requested_image_tag'), receipt.get('expected_kit_digest'),
        receipt.get('observed_runtime_image_identity'), receipt.get('image_platform'),
        receipt.get('image_evidence_source'), receipt.get('image_verification_status'),
        receipt.get(_ACCEPTANCE_MODE_FIELD, False),
        receipt.get('create_image_reference'),
        receipt.get('requested_kit_reference'),
        receipt.get('resolved_kit_digest'),
        receipt.get('observed_sandbox_id'),
        receipt.get('assembled_image_reference'),
        receipt.get('observed_assembled_image_digest'),
        None if 'observed_kit_references' not in receipt
        else tuple(receipt['observed_kit_references']),
    )


def _load_legacy(directory: pathlib.Path, workspace: pathlib.Path) -> Session:
    receipt = _decode_object(_read_regular(directory / 'receipt.json'), 'legacy Session receipt')
    expected = {
        'schema', 'workspace', 'sandbox', 'sandbox_id', 'remote',
        'manifest_sha256', 'collected', 'applied',
    }
    if set(receipt) != expected or receipt.get('schema') != 'dotfiles-ai/oc2-session/v2':
        raise WorkspaceError('OC2 transfer receipt schema is invalid')
    root = workspace.resolve(strict=True)
    if receipt['workspace'] != str(root):
        raise WorkspaceError('OC2 receipt workspace mismatch')
    manifest = _load_baseline(directory, root, receipt['manifest_sha256'])
    _validate_session_values(receipt, directory)
    stable_id = str(uuid.uuid5(uuid.NAMESPACE_URL, hashlib.sha256(
        _read_regular(directory / 'receipt.json'),
    ).hexdigest()))
    return Session(
        directory, receipt['sandbox'], receipt['sandbox_id'], receipt['remote'],
        manifest, receipt['collected'], receipt['applied'], stable_id, 0,
    )


def _load_baseline(directory: pathlib.Path, root: pathlib.Path, digest: object) -> Manifest:
    if not isinstance(digest, str) or re.fullmatch(r'[0-9a-f]{64}', digest) is None:
        raise WorkspaceError('OC2 Session Manifest digest is invalid')
    manifest = decode_manifest(_read_regular(directory / 'baseline.json'), root)
    if hashlib.sha256(manifest.encode()).hexdigest() != digest:
        raise WorkspaceError('OC2 baseline manifest digest mismatch')
    return manifest


def _split_tagged_image_reference(value: object) -> tuple[str, str] | None:
    if not isinstance(value, str) or _IMAGE_REFERENCE.fullmatch(value) is None:
        return None
    repository, separator, tag = value.rpartition(':')
    if (
        not separator
        or not repository
        or value.rfind(':') < value.rfind('/')
        or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9._-]{0,127}', tag) is None
    ):
        return None
    return repository, tag


def _validate_sbx_image_proof(
    *,
    sandbox_id: object,
    create_image_reference: object,
    requested_kit_reference: object,
    resolved_kit_digest: object,
    observed_sandbox_id: object,
    assembled_image_reference: object,
    observed_assembled_image_digest: object,
    observed_kit_references: object,
    image_evidence_source: object,
    image_verification_status: object,
) -> None:
    requested = _split_tagged_image_reference(requested_kit_reference)
    assembled = _split_tagged_image_reference(assembled_image_reference)
    if (
        not isinstance(sandbox_id, str)
        or _SANDBOX_ID.fullmatch(sandbox_id) is None
        or observed_sandbox_id != sandbox_id
        or requested is None
        or not isinstance(resolved_kit_digest, str)
        or _IMAGE_IDENTITY.fullmatch(resolved_kit_digest) is None
        or not isinstance(create_image_reference, str)
        or _KIT_REPOSITORY_DIGEST.fullmatch(create_image_reference) is None
        or create_image_reference != f'{requested[0]}@{resolved_kit_digest}'
        or assembled is None
        or assembled == requested
        or not isinstance(observed_assembled_image_digest, str)
        or _IMAGE_IDENTITY.fullmatch(observed_assembled_image_digest) is None
        or not isinstance(observed_kit_references, (tuple, list))
        or not 1 <= len(observed_kit_references) <= 128
        or any(
            not isinstance(reference, str)
            or not reference
            or len(reference) > 512
            for reference in observed_kit_references
        )
        or sum(
            reference == requested_kit_reference
            for reference in observed_kit_references
        ) != 1
        or any(
            reference.startswith(requested[0] + ':')
            and reference != requested_kit_reference
            for reference in observed_kit_references
        )
        or not isinstance(image_evidence_source, str)
        or not image_evidence_source.strip()
        or len(image_evidence_source) > 512
        or image_verification_status != 'VERIFIED'
    ):
        raise WorkspaceError('OC2 SBX image verification evidence is invalid')


def _validate_session_values(receipt: dict[str, object], directory: pathlib.Path) -> None:
    if (not isinstance(receipt['sandbox'], str)
            or re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9.-]{0,61}[A-Za-z0-9]', receipt['sandbox']) is None):
        raise WorkspaceError('OC2 receipt Sandbox identity is invalid')
    if not isinstance(receipt['sandbox_id'], str) or _SANDBOX_ID.fullmatch(receipt['sandbox_id']) is None:
        raise WorkspaceError('OC2 receipt Sandbox identifier is invalid')
    if (not isinstance(receipt['remote'], str)
            or re.fullmatch(r'/home/agent/workspace/oc2/projects/[a-f0-9]{32}', receipt['remote']) is None):
        raise WorkspaceError('OC2 receipt project path is invalid')
    if type(receipt['collected']) is not bool or type(receipt['applied']) is not bool:
        raise WorkspaceError('OC2 receipt state is invalid')
    has_image_reference = 'image_reference' in receipt
    has_image_identity = 'image_identity' in receipt
    if has_image_reference != has_image_identity:
        raise WorkspaceError('OC2 receipt image identity is incomplete')
    if has_image_reference and (
        not isinstance(receipt['image_reference'], str)
        or _IMAGE_REFERENCE.fullmatch(receipt['image_reference']) is None
        or not isinstance(receipt['image_identity'], str)
        or _IMAGE_IDENTITY.fullmatch(receipt['image_identity']) is None
    ):
        raise WorkspaceError('OC2 receipt image identity is invalid')
    legacy_image_proof_only_fields = _IMAGE_PROOF_FIELDS - {
        'image_evidence_source', 'image_verification_status',
    }
    has_image_proof = any(
        field in receipt for field in legacy_image_proof_only_fields
    )
    if has_image_proof and not _IMAGE_PROOF_FIELDS.issubset(receipt):
        raise WorkspaceError('OC2 receipt SBX image verification evidence is incomplete')
    if has_image_proof and (
        not has_image_reference
        or not isinstance(receipt['requested_image_tag'], str)
        or _IMAGE_REFERENCE.fullmatch(receipt['requested_image_tag']) is None
        or not isinstance(receipt['expected_kit_digest'], str)
        or _KIT_REPOSITORY_DIGEST.fullmatch(receipt['expected_kit_digest']) is None
        or receipt['image_reference'] != receipt['expected_kit_digest']
        or not isinstance(receipt['observed_runtime_image_identity'], str)
        or _IMAGE_IDENTITY.fullmatch(receipt['observed_runtime_image_identity']) is None
        or receipt['image_identity'] != receipt['observed_runtime_image_identity']
        or not isinstance(receipt['image_platform'], str)
        or _IMAGE_PLATFORM.fullmatch(receipt['image_platform']) is None
        or not isinstance(receipt['image_evidence_source'], str)
        or not receipt['image_evidence_source'].strip()
        or len(receipt['image_evidence_source']) > 512
        or receipt['image_verification_status'] != 'VERIFIED'
    ):
        raise WorkspaceError('OC2 receipt SBX image verification evidence is invalid')
    sbx_image_proof_only_fields = _SBX_IMAGE_PROOF_FIELDS - {
        'image_evidence_source', 'image_verification_status',
    }
    has_sbx_image_proof = any(
        field in receipt for field in sbx_image_proof_only_fields
    )
    if has_sbx_image_proof:
        if any(field in receipt for field in legacy_image_proof_only_fields | {
            'image_reference', 'image_identity',
        }):
            raise WorkspaceError('OC2 receipt mixes legacy and SBX image evidence')
        _validate_sbx_image_proof(
            sandbox_id=receipt['sandbox_id'],
            create_image_reference=receipt.get('create_image_reference'),
            requested_kit_reference=receipt.get('requested_kit_reference'),
            resolved_kit_digest=receipt.get('resolved_kit_digest'),
            observed_sandbox_id=receipt.get('observed_sandbox_id'),
            assembled_image_reference=receipt.get('assembled_image_reference'),
            observed_assembled_image_digest=receipt.get(
                'observed_assembled_image_digest',
            ),
            observed_kit_references=receipt.get('observed_kit_references'),
            image_evidence_source=receipt.get('image_evidence_source'),
            image_verification_status=receipt.get('image_verification_status'),
        )
    if (_ACCEPTANCE_MODE_FIELD in receipt
            and type(receipt[_ACCEPTANCE_MODE_FIELD]) is not bool):
        raise WorkspaceError('OC2 receipt Sandbox acceptance mode is invalid')
    if receipt['applied'] and not receipt['collected']:
        raise WorkspaceError('OC2 receipt is applied without a collection')
    expected_state = 'APPLIED' if receipt['applied'] else (
        'COLLECTED' if receipt['collected'] else 'ACTIVE'
    )
    if receipt.get('state', expected_state) != expected_state:
        raise WorkspaceError('OC2 receipt state marker is inconsistent')
    collected_dir = directory / 'collected'
    if receipt['collected'] and (
        collected_dir.is_symlink() or not collected_dir.is_dir()
    ):
        raise WorkspaceError('OC2 collection is missing or unsafe')


def _decode_object(raw: bytes, label: str) -> dict[str, object]:
    try:
        receipt = json.loads(raw)
    except (UnicodeDecodeError, json.JSONDecodeError) as exc:
        raise WorkspaceError(f'OC2 {label} is invalid') from exc
    if not isinstance(receipt, dict):
        raise WorkspaceError(f'OC2 {label} is invalid')
    return receipt


def _validate_private_directory(path: pathlib.Path) -> None:
    try:
        info = path.lstat()
    except OSError as exc:
        raise WorkspaceError('OC2 Session directory is unavailable') from exc
    if (path.is_symlink() or not stat.S_ISDIR(info.st_mode)
            or info.st_uid != os.geteuid() or stat.S_IMODE(info.st_mode) != 0o700):
        raise WorkspaceError('OC2 Session directory is unsafe')


def update(session: Session, *, collected: bool | None = None,
           applied: bool | None = None) -> Session:
    receipt_path = session.directory / 'receipt.json'
    data = _decode_object(_read_regular(receipt_path), 'transfer receipt')
    if data.get('schema') == 'dotfiles-ai/oc2-session/v3':
        if data.get('session_id') != session.session_id or \
                data.get('generation') != session.generation:
            raise WorkspaceError('OC2 Session update identity mismatch')
    elif data.get('schema') != 'dotfiles-ai/oc2-session/v2':
        raise WorkspaceError('OC2 transfer receipt schema is invalid')
    current_collected = data.get('collected')
    current_applied = data.get('applied')
    if type(current_collected) is not bool or type(current_applied) is not bool:
        raise WorkspaceError('OC2 transfer receipt state is invalid')
    if (collected is False and current_collected) or (applied is False and current_applied):
        raise WorkspaceError('OC2 Session state cannot be reversed')
    next_collected = current_collected or collected is True
    next_applied = current_applied or applied is True
    if next_applied and not next_collected:
        raise WorkspaceError('OC2 Session cannot be applied before collection')
    if next_collected and not (session.directory / 'collected').is_dir():
        raise WorkspaceError('OC2 collection is missing')
    data['collected'] = next_collected
    data['applied'] = next_applied
    if data.get('schema') == 'dotfiles-ai/oc2-session/v3':
        data['state'] = 'APPLIED' if data['applied'] else (
            'COLLECTED' if data['collected'] else 'ACTIVE'
        )
    temp = session.directory / 'receipt.json.new'
    _write_new(temp, _encoded(data))
    os.replace(temp, receipt_path)
    return Session(session.directory, session.sandbox, session.sandbox_id, session.remote,
                   session.manifest,
                   data['collected'], data['applied'], session.session_id,
                   session.generation, session.image_reference, session.image_identity,
                   session.requested_image_tag, session.expected_kit_digest,
                   session.observed_runtime_image_identity, session.image_platform,
                   session.image_evidence_source, session.image_verification_status,
                   session.sandbox_acceptance_no_provider,
                   session.create_image_reference, session.requested_kit_reference,
                   session.resolved_kit_digest, session.observed_sandbox_id,
                   session.assembled_image_reference,
                   session.observed_assembled_image_digest,
                   session.observed_kit_references)


def _encoded(value: object) -> bytes:
    return (json.dumps(value, sort_keys=True, separators=(',', ':')) + '\n').encode()


def _write_new(path: pathlib.Path, data: bytes) -> None:
    descriptor = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL |
                          getattr(os, 'O_NOFOLLOW', 0), 0o600)
    with os.fdopen(descriptor, 'wb') as stream:
        stream.write(data)


def _read_regular(path: pathlib.Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise WorkspaceError('OC2 receipt file is missing or unsafe')
    descriptor = os.open(path, os.O_RDONLY | os.O_NONBLOCK | getattr(os, 'O_NOFOLLOW', 0))
    try:
        metadata = os.fstat(descriptor)
        if not stat.S_ISREG(metadata.st_mode) or metadata.st_size > MAX_RECEIPT_BYTES:
            raise WorkspaceError('OC2 receipt file is not regular')
        chunks: list[bytes] = []
        remaining = MAX_RECEIPT_BYTES + 1
        while remaining:
            chunk = os.read(descriptor, min(remaining, 4096))
            if not chunk:
                break
            chunks.append(chunk)
            remaining -= len(chunk)
        result = b''.join(chunks)
        if len(result) > MAX_RECEIPT_BYTES:
            raise WorkspaceError('OC2 receipt file exceeds size limit')
        return result
    finally:
        os.close(descriptor)
