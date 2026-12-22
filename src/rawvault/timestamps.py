"""Anchor append-only archival evidence with standard detached OTS proofs.

An independently verified anchor establishes integrity and existence by the
anchoring block's time. Authorship, ownership and accuracy require separate
evidence. Local timestamps describe archive operations.
"""

import dataclasses
import datetime
import hashlib
import os
import pathlib
import re
import uuid
from typing import Annotated, Literal

import pydantic

import rawvault.alerts
import rawvault.config
import rawvault.ledger
import rawvault.license_snapshots
import rawvault.net
import rawvault.ots_protocol as protocol
import rawvault.storage.base as base
import rawvault.storage.local as local
import rawvault.storage.provenance as provenance

Scope = Literal["licenses", "ledger", "track_record"]
ScopeFilter = Literal["all", "licenses", "ledger", "track_record"]
SCOPES: tuple[Scope, ...] = ("licenses", "ledger", "track_record")
State = Literal[
    "pending",
    "stamp_failed",
    "calendar_upgraded",
    "bitcoin_verified",
    "verification_failed",
]
Digest = Annotated[str, pydantic.Field(pattern=r"^[a-f0-9]{64}$")]
ID = re.compile(r"[a-zA-Z0-9][a-zA-Z0-9_-]{0,63}")


class _Record(pydantic.BaseModel):
    model_config = pydantic.ConfigDict(strict=True, frozen=True, extra="forbid")


class Entry(_Record):
    """One committed lowercase SHA-256 digest and its archive identifier."""

    key_or_id: str
    sha256: Digest
    recorded_at_utc: str
    note: str = ""
    raw_sha256: Digest | None = None
    normalized_text_sha256: Digest | None = None
    change_status: rawvault.license_snapshots.ChangeStatus | None = None
    byte_size: int | None = None
    declared_category: str | None = None


class Manifest(_Record):
    """Canonical commitment to one scope and its predecessors."""

    schema_version: Literal[1] = 1
    scope: Scope
    record_id: str
    created_at_utc: str
    previous_manifest_sha256: Digest | None
    entries: tuple[Entry, ...]
    entry_count: int
    feed_count: int | None = None
    date_range_utc: tuple[str, str] | None = None

    @property
    def payload(self) -> bytes:
        """Return canonical manifest bytes."""
        return provenance.canonical_bytes(
            self.model_dump(exclude_none=True)
            | {"previous_manifest_sha256": self.previous_manifest_sha256}
        )

    @property
    def sha256(self) -> str:
        """Hash the manifest committed to by the timestamp proof."""
        return hashlib.sha256(self.payload).hexdigest()

    @property
    def stem(self) -> str:
        """Derive an immutable object stem from the recorded time and hash."""
        instant = rawvault.ledger.parse_time(self.created_at_utc)
        stamp = instant.astimezone(datetime.UTC).strftime("%Y-%m-%dT%H%M%SZ")
        return f"{_prefix(self.scope)}{stamp}_{self.sha256[:12]}"

    @property
    def key(self) -> str:
        """Return the immutable manifest key."""
        return self.stem + ".manifest.json"


class Receipt(_Record):
    """Checksum index for a standard, independently exportable proof file."""

    key: str
    sha256: Digest
    byte_size: int


class Status(_Record):
    """Immutable revision of one manifest's proof lifecycle."""

    schema_version: Literal[1] = 1
    manifest_key: str
    manifest_sha256: Digest
    previous_manifest_sha256: Digest | None
    status: State
    revision: int
    submitted_at_utc: str
    parent_status_key: str | None = None
    parent_ots_key: str | None = None
    ots_keys: tuple[str, ...] = ()
    receipts: tuple[Receipt, ...] = ()
    calendars_attempted: tuple[str, ...] = ()
    calendars_succeeded: tuple[str, ...] = ()
    errors: tuple[str, ...] = ()
    bitcoin_block_height: int | None = None
    bitcoin_block_hash: Digest | None = None
    bitcoin_block_time_utc: str | None = None
    verification_source: str | None = None
    verified_at_utc: str | None = None


def _now() -> str:
    return datetime.datetime.now(datetime.UTC).isoformat()


def _prefix(scope: Scope) -> str:
    return f"provenance/timestamps/{scope}/"


def _link(manifest: Manifest) -> str:
    parent = manifest.previous_manifest_sha256 or "genesis"
    return f"{_prefix(manifest.scope)}links/{parent}.json"


def _manifest(payload: bytes) -> Manifest:
    try:
        result = Manifest.model_validate_json(payload)
    except ValueError:
        raise base.IntegrityError("Invalid timestamp manifest") from None
    keys = tuple(entry.key_or_id for entry in result.entries)
    if (
        result.payload != payload
        or tuple(sorted(set(keys))) != keys
        or len(keys) != result.entry_count
    ):
        raise base.IntegrityError("Timestamp manifest is not canonical")
    return result


def chain(
    store: provenance.Store, scope: Scope, *, recover: bool = False
) -> list[Manifest]:
    """Validate linkage, recovering a reserved but unpublished tail if asked."""
    keys = set(store.keys(_prefix(scope)))
    manifests: dict[str | None, Manifest] = {}
    links = {key for key in keys if key.startswith(_prefix(scope) + "links/")}
    for key in keys:
        if key.endswith(".manifest.json"):
            record = _manifest(store.read(key))
            if record.key != key or record.scope != scope:
                raise base.IntegrityError("Timestamp manifest key mismatches")
            parent = record.previous_manifest_sha256
            if parent in manifests:
                raise base.IntegrityError("Timestamp chain contains a fork")
            manifests[parent] = record
    ordered: list[Manifest] = []
    previous: str | None = None
    while previous in manifests:
        item = manifests.pop(previous)
        link = _link(item)
        if link not in links or store.read(link) != item.payload:
            raise base.IntegrityError("Timestamp chain reservation is missing")
        links.remove(link)
        ordered.append(item)
        previous = item.sha256
    if manifests:
        raise base.IntegrityError("Timestamp chain contains a missing link")
    if links:
        if not recover or len(links) != 1:
            raise base.IntegrityError("Timestamp chain has an unpublished link")
        link = links.pop()
        item = _manifest(store.read(link))
        if (
            _link(item) != link
            or item.scope != scope
            or item.previous_manifest_sha256 != previous
        ):
            raise base.IntegrityError("Invalid unpublished timestamp link")
        store.put_provenance_record(item.key, item.payload)
        ordered.append(item)
    return ordered


def _status_key(manifest: Manifest, revision: int) -> str:
    return f"{manifest.stem}.status.{revision:08d}.json"


def _statuses(store: provenance.Store, record: Manifest) -> list[Status]:
    prefix = f"{record.stem}.status."
    keys = (
        key
        for key in store.keys(_prefix(record.scope))
        if key.startswith(prefix)
    )
    revisions: list[Status] = []
    for key in keys:
        try:
            value = Status.model_validate_json(store.read(key))
        except ValueError:
            raise base.IntegrityError(
                "Invalid timestamp status revision"
            ) from None
        previous = revisions[-1] if revisions else None
        if (
            key != _status_key(record, len(revisions) + 1)
            or value.revision != len(revisions) + 1
            or value.manifest_key != record.key
            or value.manifest_sha256 != record.sha256
            or value.previous_manifest_sha256 != record.previous_manifest_sha256
            or value.parent_status_key
            != (_status_key(record, previous.revision) if previous else None)
            or value.ots_keys
            != tuple(receipt.key for receipt in value.receipts)
            or (
                value.status
                in {"pending", "calendar_upgraded", "bitcoin_verified"}
                and not value.receipts
            )
            or not all(
                receipt.key.startswith(record.stem + ".")
                and receipt.key.endswith(".ots")
                for receipt in value.receipts
            )
            or (previous is not None and previous.status == "bitcoin_verified")
            or (
                previous is not None
                and previous.status == "calendar_upgraded"
                and value.status in {"pending", "stamp_failed"}
            )
            or (
                value.parent_ots_key is not None
                and (
                    previous is None
                    or value.parent_ots_key not in previous.ots_keys
                )
            )
        ):
            raise base.IntegrityError("Timestamp status chain is inconsistent")
        revisions.append(value)
    return revisions


def _new_status(
    record: Manifest, previous: Status | None, state: State
) -> Status:
    revision = previous.revision + 1 if previous else 1
    return Status(
        manifest_key=record.key,
        manifest_sha256=record.sha256,
        previous_manifest_sha256=record.previous_manifest_sha256,
        status=state,
        revision=revision,
        submitted_at_utc=_now(),
        parent_status_key=_status_key(record, revision - 1)
        if previous
        else None,
    )


def _write_status(store: provenance.Store, value: Status) -> None:
    stem = value.manifest_key.removesuffix(".manifest.json")
    store.put_provenance_record(
        f"{stem}.status.{value.revision:08d}.json",
        provenance.canonical_bytes(value.model_dump()),
    )


def _save_receipt(store: provenance.Store, key: str, proof: bytes) -> Receipt:
    store.put_provenance_record(key, proof)
    return Receipt(
        key=key, sha256=hashlib.sha256(proof).hexdigest(), byte_size=len(proof)
    )


def _existing_receipt(store: provenance.Store, key: str) -> Receipt:
    proof = store.read(key, protocol.PROOF_LIMIT)
    return Receipt(
        key=key, sha256=hashlib.sha256(proof).hexdigest(), byte_size=len(proof)
    )


def _submit(
    store: provenance.Store,
    record: Manifest,
    previous: Status | None,
    calendars: protocol.Calendars,
) -> Status:
    if previous is not None and previous.status != "stamp_failed":
        return previous
    succeeded: list[str] = []
    receipts: list[Receipt] = []
    errors: list[str] = []
    existing_keys = set(store.keys(_prefix(record.scope)))
    for url in calendars.urls:
        suffix = hashlib.sha256(url.encode()).hexdigest()[:8]
        key = f"{record.stem}.{suffix}.pending.ots"
        digest = bytes.fromhex(record.sha256)
        if key in existing_keys:
            receipt = _existing_receipt(store, key)
            protocol.parse_receipt(
                store.read(key, protocol.PROOF_LIMIT), digest
            )
        else:
            try:
                proof = calendars.submit(url, digest)
            except (rawvault.net.NetworkError, ValueError) as error:
                host = rawvault.config.provenance_host(url)
                errors.append(f"{host} {rawvault.alerts.redact(str(error))}")
                continue
            receipt = _save_receipt(store, key, proof)
        succeeded.append(url)
        receipts.append(receipt)
    value = _new_status(
        record, previous, "pending" if receipts else "stamp_failed"
    ).model_copy(
        update={
            "calendars_attempted": tuple(calendars.urls),
            "calendars_succeeded": tuple(succeeded),
            "ots_keys": tuple(receipt.key for receipt in receipts),
            "receipts": tuple(receipts),
            "errors": tuple(errors),
        }
    )
    _write_status(store, value)
    if not receipts and os.environ.get("GITHUB_ACTIONS") != "true":
        rawvault.alerts.notify(
            "Rawvault timestamp submission failed at all calendars.",
            urgent=True,
        )
    return value


def configured_calendars(
    settings: rawvault.config.Settings,
) -> protocol.Calendars:
    """Load the core-only calendar list and optional approved issuer hosts."""
    value = os.environ.get("OTS_CALENDAR_URLS")
    urls = (
        protocol.calendar_urls(value) if value else protocol.DEFAULT_CALENDARS
    )
    issuers = tuple(
        filter(
            None,
            map(str.strip, os.environ.get("OTS_ALLOWED_HOSTS", "").split(",")),
        )
    )
    return protocol.Calendars(settings, urls, issuers)


def track_entry(
    file: pathlib.Path | None, digest: str | None, record_id: str, category: str
) -> Entry:
    """Commit to a local file without using its name or uploading its bytes."""
    if (file is None) == (digest is None):
        raise ValueError("Supply exactly one local file or SHA-256 digest")
    if not ID.fullmatch(record_id) or not ID.fullmatch(category):
        raise ValueError("Record ID and category must be short identifiers")
    size = None
    if file is not None:
        digest, size = base.hash_file(file)
    if digest is None or not re.fullmatch(r"[a-fA-F0-9]{64}", digest):
        raise ValueError("Expected a 64-character SHA-256 hexadecimal digest")
    return Entry(
        key_or_id=record_id,
        sha256=digest.lower(),
        recorded_at_utc=_now(),
        byte_size=size,
        declared_category=category,
    )


def license_entries(
    store: provenance.Store, keys: list[str]
) -> tuple[Entry, ...]:
    """Commit to exact license record JSON and the snapshots it identifies."""
    rows = []
    for key in sorted(set(keys)):
        record = rawvault.license_snapshots.read_snapshot(store, key)
        rows.append(
            Entry(
                key_or_id=key,
                sha256=hashlib.sha256(store.read(key)).hexdigest(),
                recorded_at_utc=record.fetched_at_utc,
                raw_sha256=record.raw_sha256,
                normalized_text_sha256=record.normalized_text_sha256,
                change_status=record.change_status,
            )
        )
    return tuple(rows)


def _ledger_entries(
    store: provenance.Store, covered: set[str]
) -> tuple[tuple[Entry, ...], int, tuple[str, str] | None]:
    rows: dict[str, Entry] = {}
    feeds: set[str] = set()
    dates: list[str] = []
    for key in store.keys("ledger/"):
        if key in covered:
            continue
        payload = store.read(key)
        event = rawvault.ledger.decode(payload, key)
        instant = event.finished_at
        dates.append(instant)
        feeds.add(event.feed_id)
        rows[key] = Entry(
            key_or_id=key,
            sha256=hashlib.sha256(payload).hexdigest(),
            recorded_at_utc=instant,
            note="ledger_envelope",
        )
        backend: base.StorageBackend = (
            store.cloud
            if store.cloud is not None
            else local.LocalCASBackend(store.root)
        )
        for item in event.observations:
            if item.sha256 is None or item.size is None:
                continue
            blob = base.blob_key(item.sha256)
            if blob in rows or blob in covered:
                continue
            if not backend.verify(
                blob, item.sha256, item.size, full_hash=store.cloud is None
            ):
                raise base.IntegrityError(
                    "Ledger references an unverified blob"
                )
            rows[blob] = Entry(
                key_or_id=blob,
                sha256=item.sha256,
                recorded_at_utc=instant,
                byte_size=item.size,
                note="content_addressed_blob",
            )
    return (
        tuple(rows[key] for key in sorted(rows)),
        len(feeds),
        (min(dates), max(dates)) if dates else None,
    )


def stamp(
    store: provenance.Store,
    calendars: protocol.Calendars,
    scope: Scope,
    *,
    entries: tuple[Entry, ...] | None = None,
    record_id: str | None = None,
    dry_run: bool = False,
) -> tuple[Manifest | None, Status | None]:
    """Create and submit a new manifest or retry the exact existing bytes."""
    history = chain(store, scope, recover=not dry_run)
    rows = {item.key_or_id for record in history for item in record.entries}
    matching = [record for record in history if record.record_id == record_id]
    if not matching and entries is None:
        matching = history[-1:]
    if matching:
        record = matching[-1]
        revisions = _statuses(store, record)
        previous = revisions[-1] if revisions else None
        if (
            record.record_id == record_id
            or previous is None
            or (previous.status == "stamp_failed")
        ):
            if entries is not None and tuple(
                (item.key_or_id, item.sha256, item.declared_category)
                for item in entries
            ) != tuple(
                (item.key_or_id, item.sha256, item.declared_category)
                for item in record.entries
            ):
                raise ValueError(
                    "Record ID already commits to different entries"
                )
            if dry_run:
                return record, previous
            return record, _submit(store, record, previous, calendars)
    count = None
    dates = None
    if entries is None:
        if scope == "ledger":
            entries, count, dates = _ledger_entries(store, rows)
        elif scope == "licenses":
            entries = license_entries(
                store,
                [
                    key
                    for key in store.keys("provenance/licenses/")
                    if key not in rows
                ],
            )
        else:
            raise ValueError(
                "Track-record commitment requires a file or digest"
            )
    if not entries:
        return None, None
    identity = record_id or uuid.uuid4().hex
    if not ID.fullmatch(identity):
        raise ValueError("Invalid timestamp record identifier")
    record = Manifest(
        scope=scope,
        record_id=identity,
        created_at_utc=_now(),
        previous_manifest_sha256=history[-1].sha256 if history else None,
        entries=tuple(sorted(entries, key=lambda entry: entry.key_or_id)),
        entry_count=len(entries),
        feed_count=count,
        date_range_utc=dates,
    )
    _manifest(record.payload)
    if dry_run:
        return record, None
    store.put_provenance_record(_link(record), record.payload)
    store.put_provenance_record(record.key, record.payload)
    return record, _submit(store, record, None, calendars)


def _checked_proof(
    store: provenance.Store, record: Manifest, reference: Receipt
) -> bytes:
    proof = store.read(reference.key, protocol.PROOF_LIMIT)
    if (
        len(proof) != reference.byte_size
        or hashlib.sha256(proof).hexdigest() != reference.sha256
    ):
        raise protocol.ProofError("Stored OpenTimestamps checksum mismatch")
    protocol.parse_receipt(proof, bytes.fromhex(record.sha256))
    return proof


def _bitcoin(
    settings: rawvault.config.Settings,
    source: str,
    record: Manifest,
    proof: bytes,
) -> protocol.Block:
    tree = protocol.parse_receipt(proof, bytes.fromhex(record.sha256))
    commitments = protocol.bitcoin_attestations(tree)
    if not commitments:
        raise protocol.ProofError("Detached proof has no Bitcoin attestation")
    for height, root in commitments:
        try:
            return protocol.verify_block(settings, source, height, root)
        except protocol.ProofError:
            continue
    raise protocol.ProofError("No Bitcoin attestation matched a block header")


def _upgrade_pending(
    store: provenance.Store,
    record: Manifest,
    previous: Status,
    calendars: protocol.Calendars,
    *,
    dry_run: bool,
) -> Status | None:
    next_status = _new_status(record, previous, "calendar_upgraded")
    errors = []
    for reference in previous.receipts:
        upgraded: bytes | None
        proof = _checked_proof(store, record, reference)
        digest = bytes.fromhex(record.sha256)
        suffix = hashlib.sha256(reference.key.encode()).hexdigest()[:8]
        key = f"{record.stem}.{suffix}.confirmed.{next_status.revision:08d}.ots"
        if key in store.keys(_prefix(record.scope)):
            upgraded = store.read(key, protocol.PROOF_LIMIT)
        else:
            try:
                upgraded = calendars.upgrade(
                    protocol.parse_receipt(proof, digest)
                )
            except rawvault.net.NetworkError as error:
                errors.append(error)
                continue
            if upgraded is None:
                continue
        bitcoin = protocol.bitcoin_attestations(
            protocol.parse_receipt(upgraded, digest)
        )
        if not bitcoin:
            raise protocol.ProofError(
                "Confirmed proof has no Bitcoin attestation"
            )
        if dry_run:
            return None
        receipt = _save_receipt(store, key, upgraded)
        return next_status.model_copy(
            update={
                "parent_ots_key": reference.key,
                "ots_keys": (key,),
                "receipts": (receipt,),
                "bitcoin_block_height": bitcoin[0][0],
            }
        )
    if errors and len(errors) == len(previous.receipts):
        raise errors[0]
    return None


def _selected(scope: ScopeFilter) -> tuple[Scope, ...]:
    return SCOPES if scope == "all" else (scope,)


def upgrade(
    store: provenance.Store,
    calendars: protocol.Calendars,
    scope: ScopeFilter,
    source: str | None,
    *,
    dry_run: bool,
) -> list[Status]:
    """Append upgraded and independently checked proof revisions."""
    results: list[Status] = []
    for selected in _selected(scope):
        for record in chain(store, selected, recover=not dry_run):
            revisions = _statuses(store, record)
            if not revisions or revisions[-1].status not in {
                "pending",
                "calendar_upgraded",
            }:
                continue
            current = revisions[-1]
            try:
                if current.status == "pending":
                    updated = _upgrade_pending(
                        store, record, current, calendars, dry_run=dry_run
                    )
                    if updated is None:
                        continue
                    _write_status(store, updated)
                    results.append(updated)
                    current = updated
                if source:
                    reference = current.receipts[0]
                    proof = _checked_proof(store, record, reference)
                    block = _bitcoin(calendars.settings, source, record, proof)
                    if not dry_run:
                        value = _new_status(
                            record, current, "bitcoin_verified"
                        ).model_copy(
                            update=dataclasses.asdict(block)
                            | {
                                "ots_keys": (reference.key,),
                                "receipts": (reference,),
                                "parent_ots_key": reference.key,
                            }
                        )
                        _write_status(store, value)
                        results.append(value)
            except protocol.ProofError as error:
                failed = _new_status(
                    record, current, "verification_failed"
                ).model_copy(
                    update={
                        "errors": (rawvault.alerts.redact(str(error)),),
                    }
                )
                if not dry_run:
                    _write_status(store, failed)
                results.append(failed)
    return results


def verify(
    store: provenance.Store,
    settings: rawvault.config.Settings,
    scope: ScopeFilter,
    source: str | None,
) -> list[Status]:
    """Replay chains and receipts and optionally corroborate Bitcoin headers."""
    verified: list[Status] = []
    for selected in _selected(scope):
        for record in chain(store, selected):
            revisions = _statuses(store, record)
            if not revisions:
                raise base.IntegrityError("Timestamp manifest has no status")
            for status in revisions:
                if (
                    status.status
                    in {"pending", "calendar_upgraded", "bitcoin_verified"}
                    and not status.receipts
                ):
                    raise base.IntegrityError(
                        "Timestamp status lacks its proof"
                    )
                for receipt in status.receipts:
                    proof = _checked_proof(store, record, receipt)
                    if status.status in {
                        "calendar_upgraded",
                        "bitcoin_verified",
                    }:
                        tree = protocol.parse_receipt(
                            proof, bytes.fromhex(record.sha256)
                        )
                        heights = {
                            height
                            for height, _ in protocol.bitcoin_attestations(tree)
                        }
                        if status.bitcoin_block_height not in heights:
                            raise protocol.ProofError(
                                "Timestamp status height lacks its attestation"
                            )
                        if source and status == revisions[-1]:
                            block = _bitcoin(settings, source, record, proof)
                            if status.status == "bitcoin_verified" and (
                                block.bitcoin_block_hash
                                != status.bitcoin_block_hash
                                or block.bitcoin_block_height
                                != status.bitcoin_block_height
                            ):
                                raise protocol.ProofError(
                                    "Recorded Bitcoin block differs"
                                )
            verified.append(revisions[-1])
    return verified
