"""DirectML execution evidence read from the ONNX Runtime sessions of one OCR run.

A configured provider list is only a request. The evidence adapter disables
ONNX Runtime's implicit CPU fallback before prediction and, after prediction,
reads which provider executed each node (graph assignment or session profile).
``OcrOwnedProfileFiles`` ends, deletes and proves absent the profile files; this
module decides what their contents prove. A session the runtime creates itself
(the vertical reader's recognizers) records its graph assignment, and
``prove_directml_session`` proves it when it is created, before it runs.
"""

from __future__ import annotations

import json
import re
import stat
from collections.abc import Callable, Iterable, Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from capture_runtime.ocr.domain.evidence.models import (
    DirectMlExecutionEvidence as OcrExecutionEvidence,
)
from capture_runtime.ocr.domain.evidence.models import SessionDeviceProof as OcrSessionDeviceProof
from capture_runtime.ocr.infrastructure.ocr_execution_profile_files import (
    OcrExecutionEvidenceFailure,
    OcrOwnedProfileFiles,
)
from capture_runtime.worker_probe import EngineRuntimeUnavailableError


class OcrExecutionEvidenceError(EngineRuntimeUnavailableError):
    """Aggregate fail-closed result for ORT evidence or profile cleanup."""

    def __init__(
        self,
        failures: Iterable[OcrExecutionEvidenceFailure],
        *,
        cleanup_verified: bool,
    ) -> None:
        self.failures = tuple(failures)
        self.cleanup_failures = self.failures
        self.cleanup_verified = cleanup_verified
        self.profile_paths_absent = cleanup_verified
        message_labels = [
            "profile does not belong" if failure.code == "profile_path_foreign" else failure.code
            for failure in self.failures
        ]
        labels = ",".join(
            label
            + (f"@session-{failure.session_index + 1}" if failure.session_index is not None else "")
            for label, failure in zip(message_labels, self.failures, strict=True)
        )
        cleanup = "verified" if cleanup_verified else "unverified"
        super().__init__(
            "DML execution evidence failed; "
            f"failures={labels or 'unknown'}; profile cleanup={cleanup}."
        )


class OcrInferenceCleanupError(EngineRuntimeUnavailableError):
    """A primary OCR failure whose owned-profile cleanup also failed.

    The public message contains only stable failure codes.  The original
    inference exception remains the Python cause, while cleanup evidence is
    available as typed fields for the owning adapter and tests.
    """

    def __init__(
        self,
        *,
        primary_code: str,
        cleanup_error: OcrExecutionEvidenceError,
    ) -> None:
        self.primary_code = primary_code
        self.cleanup_failures = cleanup_error.failures
        self.cleanup_verified = cleanup_error.cleanup_verified
        self.profile_paths_absent = cleanup_error.profile_paths_absent
        cleanup_codes = ",".join(dict.fromkeys(item.code for item in self.cleanup_failures))
        super().__init__(
            f"{primary_code}; OCR profile cleanup failed "
            f"(codes={cleanup_codes or 'unknown'}; "
            f"residue={'absent' if self.cleanup_verified else 'present-or-unknown'})."
        )


class OcrExecutionEvidenceAdapter(Protocol):
    """Internal seam for provider preparation and post-prediction execution proof."""

    def prepare(self, pipeline: Any, *, expected_device_id: int | None = None) -> None: ...

    def finalize(
        self, pipeline: Any, *, ran_sessions_only: bool = False
    ) -> OcrExecutionEvidence: ...

    def abort(self, pipeline: Any | None = None) -> None: ...


def _paddle_onnx_sessions(pipeline: Any) -> tuple[Any, ...]:
    """Find the ONNX sessions owned by the Paddle OCR pipeline.

    PaddleOCR's public wrapper intentionally does not expose provider
    assignment.  Its PaddleX pipeline does, however, retain one runner for
    each OCR model.  Keeping this traversal here gives the runtime one
    narrowly-scoped internal adapter instead of spreading PaddleX knowledge
    into the worker and projection modules.
    """

    roots = [pipeline]
    visited_roots: set[int] = set()
    sessions: list[Any] = []
    visited_sessions: set[int] = set()
    while roots:
        root = roots.pop()
        if root is None or id(root) in visited_roots:
            continue
        visited_roots.add(id(root))
        nested = getattr(root, "paddlex_pipeline", None)
        if nested is not None:
            roots.append(nested)
        for child_name in ("doc_preprocessor_pipeline",):
            child = getattr(root, child_name, None)
            if child is not None:
                roots.append(child)
        for model_name in (
            "text_det_model",
            "text_rec_model",
            "textline_orientation_model",
        ):
            model = getattr(root, model_name, None)
            runner = getattr(model, "runner", None)
            session = getattr(runner, "session", None)
            if session is not None and id(session) not in visited_sessions:
                visited_sessions.add(id(session))
                sessions.append(session)
    return tuple(sessions)


# The session option under which ONNX Runtime records which provider got each node.
GRAPH_ASSIGNMENT_RECORDING_OPTION = "session.record_ep_graph_assignment_info"
_DML_FIRST_PROVIDERS = ("DmlExecutionProvider", "CPUExecutionProvider")
_ALLOWED_ORT_NODE_PROVIDERS = frozenset(
    {
        "DmlExecutionProvider",
        "CPUExecutionProvider",
    }
)


class _UnknownExecutionProviderError(EngineRuntimeUnavailableError):
    """A provider name outside the canonical ORT execution policy."""

    def __init__(self) -> None:
        super().__init__("OCR execution evidence has an unknown provider.")


@dataclass(slots=True)
class _GraphAssignmentReading:
    """What one graph-assignment read found that finalize's cleanup and result depend on."""

    recording_off: bool = False
    unknown_provider: _UnknownExecutionProviderError | None = None


def _session_graph_assignments(session: Any) -> list[Any] | None:
    """Return one session's graph assignments, or None when ORT did not record them."""

    get_assignments = session.get_provider_graph_assignment_info
    try:
        session_assignments = get_assignments()
    except Exception as error:
        if _is_ort_graph_assignment_unavailable(error):
            # PaddleX 3.7 cannot set ORT's internal graph assignment recording
            # option through its public engine_config.  In that supported case,
            # use the already-configured execution profile.  This is
            # deliberately a selection fallback only: the profile parser
            # remains the same fail-closed evidence path and no profile is
            # trusted before prediction has completed.
            return None
        raise EngineRuntimeUnavailableError(
            "DML execution evidence could not be read from ONNX Runtime."
        ) from error
    if not isinstance(session_assignments, list):
        raise EngineRuntimeUnavailableError(
            "DML execution evidence has an invalid ONNX Runtime graph assignment."
        )
    return session_assignments


def _provider_node_counts(provider: object) -> tuple[int, int]:
    """Return one node count for an exact, allowlisted provider name."""

    if type(provider) is not str or provider not in _ALLOWED_ORT_NODE_PROVIDERS:
        raise _UnknownExecutionProviderError()
    if provider == "DmlExecutionProvider":
        return 1, 0
    return 0, 1


def _profile_node_counts(value: object) -> tuple[int, int]:
    if not isinstance(value, list):
        raise EngineRuntimeUnavailableError("OCR execution profile has an invalid shape.")
    dml_nodes = 0
    cpu_nodes = 0
    for event in value:
        if not isinstance(event, dict):
            raise EngineRuntimeUnavailableError("OCR execution profile has an invalid event.")
        if event.get("cat") != "Node":
            continue
        args = event.get("args")
        if not isinstance(args, dict):
            raise EngineRuntimeUnavailableError("OCR execution profile has an invalid node event.")
        provider = args.get("provider")
        dml_count, cpu_count = _provider_node_counts(provider)
        dml_nodes += dml_count
        cpu_nodes += cpu_count
    return dml_nodes, cpu_nodes


def _canonical_dml_device_id(
    session: Any,
    expected_device_id: int | None,
    report_stage: Callable[[str], None],
) -> int | None:
    """Read and validate one ORT session's DirectML device_id against the plan."""
    if expected_device_id is None:
        return None
    get_options = getattr(session, "get_provider_options", None)
    if not callable(get_options):
        report_stage("ocr-dml-device-id-unobservable")
        return None
    try:
        options = get_options()
    except Exception:
        # Some supported ORT builds expose the method but do not expose
        # provider options.  Execution proof still comes from the post-predict
        # profile, never this optional readback.
        report_stage("ocr-dml-device-id-unobservable")
        return None
    if not isinstance(options, Mapping):
        raise EngineRuntimeUnavailableError("DML provider options have an invalid shape.")
    if "DmlExecutionProvider" not in options:
        report_stage("ocr-dml-device-id-unobservable")
        return None
    dml_options = options["DmlExecutionProvider"]
    if not isinstance(dml_options, Mapping):
        raise EngineRuntimeUnavailableError("DML provider options have an invalid shape.")
    if "device_id" not in dml_options:
        report_stage("ocr-dml-device-id-unobservable")
        return None
    reported = dml_options["device_id"]
    if isinstance(reported, int) and not isinstance(reported, bool):
        canonical_id = reported
    elif isinstance(reported, str) and re.fullmatch(r"(?:0|[1-9][0-9]*)", reported):
        canonical_id = int(reported)
    else:
        report_stage("ocr-dml-device-id-mismatch")
        raise EngineRuntimeUnavailableError("DML session device_id is invalid")
    if canonical_id != expected_device_id:
        report_stage("ocr-dml-device-id-mismatch")
        raise EngineRuntimeUnavailableError(
            "DML session device_id does not match the retained OCR plan"
        )
    return canonical_id


def _dml_first_session_device_id(
    session: Any,
    expected_device_id: int | None,
    report_stage: Callable[[str], None],
) -> int | None:
    """Require a DML-first session, and return its device_id when ORT exposes it."""

    get_providers = getattr(session, "get_providers", None)
    if not callable(get_providers):
        raise EngineRuntimeUnavailableError(
            "DML provider identity is unavailable: ONNX Runtime session "
            "does not expose get_providers()."
        )
    try:
        providers = tuple(get_providers())
    except Exception as error:
        raise EngineRuntimeUnavailableError(
            "DML provider identity could not be read from ONNX Runtime."
        ) from error
    if providers != _DML_FIRST_PROVIDERS:
        raise EngineRuntimeUnavailableError(
            "DML provider identity mismatch: expected one DML-first session "
            f"with providers {list(_DML_FIRST_PROVIDERS)!r}, observed {list(providers)!r}."
        )
    return _canonical_dml_device_id(session, expected_device_id, report_stage)


def _disable_session_fallback(session: Any) -> None:
    disable_fallback = getattr(session, "disable_fallback", None)
    if not callable(disable_fallback):
        raise EngineRuntimeUnavailableError(
            "DML execution evidence is unavailable: ONNX Runtime fallback cannot be disabled."
        )
    try:
        disabled = disable_fallback()
    except Exception as error:
        raise EngineRuntimeUnavailableError(
            "DML execution evidence could not disable ONNX Runtime fallback."
        ) from error
    if disabled is False:
        raise EngineRuntimeUnavailableError(
            "DML execution evidence could not disable ONNX Runtime fallback."
        )


def prove_directml_session(session: Any, *, expected_device_id: int) -> OcrSessionDeviceProof:
    """Prove that a session the runtime just created runs on DirectML, or fail closed.

    The session must have been created with ``GRAPH_ASSIGNMENT_RECORDING_OPTION``.
    ONNX Runtime assigns every node when it creates a session, so the proof needs no
    run: a session that no page has used yet is proven like the others. Afterwards the
    session cannot fall back to the CPU, so a DirectML failure during a run raises.
    """

    device_id = _dml_first_session_device_id(session, expected_device_id, lambda _stage: None)
    _disable_session_fallback(session)
    if not callable(getattr(session, "get_provider_graph_assignment_info", None)):
        raise EngineRuntimeUnavailableError(
            "DML execution evidence is unavailable: ONNX Runtime does not expose "
            "its graph assignment."
        )
    assignments = _session_graph_assignments(session)
    if assignments is None:
        raise EngineRuntimeUnavailableError(
            "DML execution evidence is unavailable: ONNX Runtime did not record "
            "its graph assignment."
        )
    return _graph_session_proof(0, device_id, _assignment_evidence(assignments))


class PaddleOcrExecutionEvidenceAdapter:
    """Disable ORT fallback and prove provider assignment after prediction.

    PaddleX does not expose a stable graph-assignment API in every supported
    ONNX Runtime build. The graph API is preferred when available on every
    OCR session and its recording option is enabled; otherwise the session
    profile is read only after prediction. Preparation intentionally never
    returns resolved evidence because provider configuration is not execution
    proof.
    """

    def __init__(
        self,
        profile_file_prefix: Path,
        *,
        stage_reporter: Callable[[str], None] | None = None,
    ) -> None:
        self._profile_files = OcrOwnedProfileFiles(profile_file_prefix)
        self._stage_reporter = stage_reporter
        self._sessions: tuple[Any, ...] = ()
        self._cleanup_sessions: tuple[Any, ...] = ()
        self._lifecycle = "idle"
        self._expected_device_id: int | None = None
        self._session_device_ids: tuple[int | None, ...] = ()
        self._session_proofs: tuple[OcrSessionDeviceProof, ...] = ()

    def _report_stage(self, stage: str) -> None:
        if self._stage_reporter is not None:
            self._stage_reporter(stage)

    def prepare(self, pipeline: Any, *, expected_device_id: int | None = None) -> None:
        sessions = _paddle_onnx_sessions(pipeline)
        self._sessions = sessions
        self._cleanup_sessions = ()
        self._expected_device_id = expected_device_id
        self._session_device_ids = ()
        self._session_proofs = ()
        self._lifecycle = "prepared"
        if not sessions:
            raise EngineRuntimeUnavailableError(
                "DML execution evidence is unavailable: PaddleOCR created no ONNX sessions."
            )
        session_device_ids: list[int | None] = []
        for session in sessions:
            session_device_ids.append(
                _dml_first_session_device_id(session, expected_device_id, self._report_stage)
            )
            self._cleanup_sessions += (session,)
            # Register ownership before invoking the mutating ORT call.  A
            # provider can throw after partially enabling profiling; retaining
            # it here lets abort() close and prove that session as well.
            _disable_session_fallback(session)
        self._session_device_ids = tuple(session_device_ids)
        return None

    def finalize(self, pipeline: Any, *, ran_sessions_only: bool = False) -> OcrExecutionEvidence:
        """Read provider evidence after the pipeline has run inference.

        With ran_sessions_only, profile evidence is required only from the sessions
        that executed nodes (a run in which no page had text runs only text detection);
        every one of those must still show DirectML nodes. Graph-assignment evidence
        does not depend on what ran, so it is required from every session either way.
        """

        sessions = self._sessions or _paddle_onnx_sessions(pipeline)
        if not sessions:
            raise EngineRuntimeUnavailableError(
                "DML execution evidence is unavailable: PaddleOCR created no ONNX sessions."
            )
        if all(
            callable(getattr(session, "get_provider_graph_assignment_info", None))
            for session in sessions
        ):
            reading = _GraphAssignmentReading()
            try:
                evidence = self._evidence_from_graph_assignments(sessions, reading)
            finally:
                # With graph evidence the profiles are still parsed and validated,
                # then deleted and proven absent, whatever happened; only their
                # node counts are not used as evidence.
                if not reading.recording_off:
                    self._close_profiles_after_graph_reading(sessions, reading.unknown_provider)
            if evidence is not None:
                self._mark_finalized()
                return evidence
            if not reading.recording_off:
                # Only an unknown provider leaves a recorded graph without evidence.
                self._mark_finalized()
                raise OcrExecutionEvidenceError(
                    [OcrExecutionEvidenceFailure("graph_unknown_provider")],
                    cleanup_verified=True,
                ) from reading.unknown_provider

        evidence = self._profile_evidence(sessions, ran_sessions_only=ran_sessions_only)
        self._mark_finalized()
        return evidence

    def _evidence_from_graph_assignments(
        self, sessions: tuple[Any, ...], reading: _GraphAssignmentReading
    ) -> OcrExecutionEvidence | None:
        """Count the nodes ORT assigned to each provider, in every session.

        Returns None, for finalize to read the profiles instead, when ORT did
        not record the assignments (``reading.recording_off``), and None when a
        provider is unknown (``reading.unknown_provider``). After an unknown
        provider the remaining sessions are still read, so a later failure is
        not hidden.
        """

        assignments: list[Any] = []
        session_proofs: list[OcrSessionDeviceProof] = []
        for session_index, session in enumerate(sessions):
            session_assignments = _session_graph_assignments(session)
            if session_assignments is None:
                reading.recording_off = True
                return None
            assignments.extend(session_assignments)
            try:
                session_evidence = _assignment_evidence(session_assignments)
            except _UnknownExecutionProviderError as error:
                reading.unknown_provider = error
                continue
            if self._expected_device_id is not None:
                session_proofs.append(
                    _graph_session_proof(
                        session_index, self._session_device_id(session_index), session_evidence
                    )
                )
        try:
            evidence = _assignment_evidence(assignments)
        except _UnknownExecutionProviderError as error:
            reading.unknown_provider = error
        if reading.unknown_provider is not None:
            return None
        if not session_proofs:
            return evidence
        return OcrExecutionEvidence(
            dml_node_count=evidence.dml_node_count,
            cpu_node_count=evidence.cpu_node_count,
            source=evidence.source,
            session_device_proofs=tuple(session_proofs),
        )

    def _session_device_id(self, session_index: int) -> int | None:
        if session_index < len(self._session_device_ids):
            return self._session_device_ids[session_index]
        return None

    def _close_profiles_after_graph_reading(
        self,
        sessions: tuple[Any, ...],
        unknown_provider: _UnknownExecutionProviderError | None,
    ) -> None:
        """Close the profiles; an unknown provider is listed before the cleanup failures."""

        try:
            self._close_profiles(sessions, read_profiles=True)
        except OcrExecutionEvidenceError as cleanup_error:
            if unknown_provider is None:
                raise
            raise OcrExecutionEvidenceError(
                [
                    OcrExecutionEvidenceFailure("graph_unknown_provider"),
                    *cleanup_error.failures,
                ],
                cleanup_verified=cleanup_error.cleanup_verified,
            ) from unknown_provider

    def abort(self, pipeline: Any | None = None) -> None:
        """Close all prepared sessions and prove owned profiles are absent.

        Aborting intentionally does not parse profile contents: inference did
        not complete, so no provider evidence is accepted.  It still ends all
        known sessions, discovers stale files for this prefix, deletes each
        owned file, and requires a successful absence probe.  A failure leaves
        the session set retained so the caller can retry idempotently.

        A pipeline this adapter never prepared has no open profile: a handed-on
        pipeline's profiles ended with its evidence in the earlier run, and a CPU
        pipeline does not profile.  Ending such a session again returns no file,
        which would hide the page's own failure behind a cleanup failure.
        """

        if self._lifecycle in {"aborted", "finalized"} and not self._sessions:
            return None
        sessions = self._cleanup_sessions
        if not sessions and pipeline is not None and self._lifecycle != "idle":
            try:
                sessions = _paddle_onnx_sessions(pipeline)
            except Exception as error:
                raise OcrExecutionEvidenceError(
                    [OcrExecutionEvidenceFailure("profile_session_discovery_failed")],
                    cleanup_verified=False,
                ) from error
        self._close_profiles(sessions, read_profiles=False)
        self._sessions = ()
        self._cleanup_sessions = ()
        self._lifecycle = "aborted"
        return None

    def _mark_finalized(self) -> None:
        self._sessions = ()
        self._cleanup_sessions = ()
        self._lifecycle = "finalized"
        self._session_proofs = ()

    def _close_profiles(
        self,
        sessions: tuple[Any, ...],
        *,
        read_profiles: bool,
    ) -> list[tuple[int | None, tuple[int, int]]]:
        """End, read, delete and prove absent every owned profile, failing closed.

        Returns the node counts of each profile read, with the session that
        returned it. Without ``read_profiles`` no profile is parsed.
        """

        owned = self._profile_files.gather(sessions)
        profile_counts: list[tuple[int | None, tuple[int, int]]] = []
        if read_profiles:
            for profile_path, session_index in owned.readable:
                counts = _read_profile_node_counts(profile_path, owned.failures, session_index)
                if counts is not None:
                    profile_counts.append((session_index, counts))
        cleanup_verified = self._profile_files.remove(owned)
        if owned.failures:
            raise OcrExecutionEvidenceError(
                owned.failures,
                cleanup_verified=cleanup_verified,
            )
        return profile_counts

    def _profile_evidence(
        self, sessions: tuple[Any, ...], *, ran_sessions_only: bool = False
    ) -> OcrExecutionEvidence:
        """Read and clean all sessions, collecting failures before failing closed."""

        profile_counts = self._close_profiles(sessions, read_profiles=True)
        dml_nodes = sum(counts[0] for _, counts in profile_counts)
        cpu_nodes = sum(counts[1] for _, counts in profile_counts)
        session_counts = {
            session_index: counts
            for session_index, counts in profile_counts
            if session_index is not None
        }
        if self._expected_device_id is not None:
            # Every session needs its own profile. A session without node events did
            # not run; only a run without text may leave its sessions unproven that way.
            proven = [
                index
                for index in range(len(sessions))
                if not ran_sessions_only or sum(session_counts.get(index, (0, 0))) > 0
            ]
            if (
                set(session_counts) != set(range(len(sessions)))
                or not proven
                or any(session_counts[index][0] < 1 for index in proven)
            ):
                raise EngineRuntimeUnavailableError(
                    "DML execution evidence is not associated with every OCR session"
                    + (" that ran." if ran_sessions_only else ".")
                )
            session_proofs = tuple(
                OcrSessionDeviceProof(
                    session_index=index,
                    providers=("DmlExecutionProvider", "CPUExecutionProvider"),
                    dml_device_id=self._session_device_id(index),
                    fallback_disabled=True,
                    dml_node_count=session_counts[index][0],
                    evidence_source="ort-profile",
                    cpu_node_count=session_counts[index][1],
                )
                for index in proven
            )
        else:
            session_proofs = ()
        return OcrExecutionEvidence(
            dml_node_count=dml_nodes,
            cpu_node_count=cpu_nodes,
            session_device_proofs=session_proofs,
        )


def _read_profile_node_counts(
    profile_path: Path,
    failures: list[OcrExecutionEvidenceFailure],
    session_index: int | None,
) -> tuple[int, int] | None:
    """Parse one owned profile into DML and CPU node counts, recording why it cannot be."""

    try:
        profile_stat = profile_path.lstat()
    except FileNotFoundError:
        failures.append(OcrExecutionEvidenceFailure("profile_missing", session_index))
        return None
    except Exception:
        failures.append(OcrExecutionEvidenceFailure("profile_presence_unknown", session_index))
        return None
    if stat.S_ISLNK(profile_stat.st_mode) or not stat.S_ISREG(profile_stat.st_mode):
        failures.append(OcrExecutionEvidenceFailure("profile_invalid", session_index))
        return None
    try:
        profile_text = profile_path.read_text(encoding="utf-8")
    except Exception:
        failures.append(OcrExecutionEvidenceFailure("profile_read_failed", session_index))
        return None
    try:
        profile = json.loads(profile_text)
        return _profile_node_counts(profile)
    except _UnknownExecutionProviderError:
        failures.append(OcrExecutionEvidenceFailure("profile_unknown_provider", session_index))
        return None
    except (json.JSONDecodeError, EngineRuntimeUnavailableError, TypeError, ValueError):
        failures.append(OcrExecutionEvidenceFailure("profile_invalid", session_index))
        return None


def _assignment_evidence(assignments: list[Any]) -> OcrExecutionEvidence:
    dml_nodes = 0
    cpu_nodes = 0
    for assignment in assignments:
        provider = getattr(assignment, "ep_name", None)
        get_nodes = getattr(assignment, "get_nodes", None)
        if not callable(get_nodes):
            raise EngineRuntimeUnavailableError(
                "DML execution evidence has an invalid ONNX Runtime graph assignment."
            )
        try:
            nodes = get_nodes()
        except Exception as error:
            raise EngineRuntimeUnavailableError(
                "DML execution evidence could not read ONNX Runtime graph nodes."
            ) from error
        if not isinstance(nodes, list):
            raise EngineRuntimeUnavailableError(
                "DML execution evidence has an invalid ONNX Runtime graph node list."
            )
        dml_count, cpu_count = _provider_node_counts(provider)
        dml_nodes += len(nodes) * dml_count
        cpu_nodes += len(nodes) * cpu_count
    return OcrExecutionEvidence(
        dml_node_count=dml_nodes,
        cpu_node_count=cpu_nodes,
        source="ort-graph-assignment",
    )


def _graph_session_proof(
    session_index: int, device_id: int | None, session_evidence: OcrExecutionEvidence
) -> OcrSessionDeviceProof:
    if session_evidence.dml_node_count < 1:
        raise EngineRuntimeUnavailableError(
            "DML execution evidence contained zero assigned DML nodes."
        )
    return OcrSessionDeviceProof(
        session_index=session_index,
        providers=_DML_FIRST_PROVIDERS,
        dml_device_id=device_id,
        fallback_disabled=True,
        dml_node_count=session_evidence.dml_node_count,
        evidence_source=session_evidence.source,
        cpu_node_count=session_evidence.cpu_node_count,
    )


def _is_ort_graph_assignment_unavailable(error: Exception) -> bool:
    """Recognize ORT's public signal that graph assignment recording is off.

    ``InferenceSession.get_provider_graph_assignment_info`` is present in
    recent ORT builds, but it raises until the internal session option
    ``session.record_ep_graph_assignment_info`` has been enabled.  PaddleX's
    supported runner cannot set that option through ``engine_config``.  Keep
    this compatibility check narrowly keyed to ORT's documented option name;
    unrelated graph API errors must remain fail-closed.
    """

    return GRAPH_ASSIGNMENT_RECORDING_OPTION in str(error)


__all__ = [
    "GRAPH_ASSIGNMENT_RECORDING_OPTION",
    "OcrExecutionEvidence",
    "OcrExecutionEvidenceAdapter",
    "OcrExecutionEvidenceError",
    "OcrExecutionEvidenceFailure",
    "OcrInferenceCleanupError",
    "OcrSessionDeviceProof",
    "PaddleOcrExecutionEvidenceAdapter",
    "prove_directml_session",
]
