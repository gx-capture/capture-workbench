use std::{
    collections::{HashMap, HashSet},
    env,
    sync::{
        atomic::{AtomicUsize, Ordering},
        Mutex,
    },
};

use serde_json::{json, Value};
use sha2::{Digest, Sha256};

use crate::http::{api_error, api_error_details, find_bytes, Request, Response};

mod capture_control;
mod ingestions;
use capture_control::CaptureControl;
#[cfg(test)]
use capture_control::CaptureControlSettings;
use ingestions::IngestionRecord;

const RUNTIME_VERSION: &str = env!("CARGO_PKG_VERSION");
const API_VERSION: &str = "2.0";
const SCHEMA_VERSION: &str = "2";
const CREATED_AT: &str = "2000-01-01T00:00:00Z";
const COMPLETED_AT: &str = "2000-01-01T00:00:01Z";

#[cfg(test)]
mod tests;

pub struct FixtureSettings {
    pub api_token: String,
    max_upload_bytes: usize,
    capture_control: CaptureControl,
}

impl FixtureSettings {
    pub fn from_env() -> Result<Self, String> {
        let api_token = required_env("CAPTURE_API_TOKEN")?;
        if api_token.len() < 32 {
            return Err("CAPTURE_API_TOKEN must contain at least 32 characters.".into());
        }
        let max_upload_bytes = env::var("CAPTURE_MAX_UPLOAD_BYTES")
            .unwrap_or_else(|_| (50 * 1024 * 1024).to_string())
            .parse::<usize>()
            .map_err(|_| "CAPTURE_MAX_UPLOAD_BYTES must be a positive integer.".to_string())?;
        if max_upload_bytes == 0 {
            return Err("CAPTURE_MAX_UPLOAD_BYTES must be positive.".into());
        }
        Ok(Self {
            api_token,
            max_upload_bytes,
            capture_control: CaptureControl::from_env(),
        })
    }
}

#[derive(Clone)]
struct CaptureRecord {
    capture_id: String,
    ingestion_id: String,
    kind: String,
    source: Value,
    raw: Value,
    result: Value,
    /// Requested with `structuringMode: "host"`: the host structures the raw
    /// text, so the capture waits at the checkpoint instead of completing.
    host_structured: bool,
    /// A host-structured capture was seen at its checkpoint; it stays there
    /// whatever the hold says later.
    checkpoint_reached: bool,
    /// Set when a cancel reached the capture before it ended, with how far
    /// the capture had come.
    cancelled: Option<CancelledAt>,
    /// Terminal error selected at start, independent of later control changes.
    failure: Option<&'static str>,
}

/// Where a cancel ended a capture. As in the product runtime, a cancel at the
/// checkpoint keeps the extraction's progress, raw text and OCR projection
/// and is the event after the checkpoint's.
#[derive(Clone, Copy, PartialEq, Eq)]
enum CancelledAt {
    Extracting,
    Checkpoint,
}

const CAPTURE_FAILURE_CODE: &str = "extraction_failed";
const CAPTURE_FAILURE_MESSAGE: &str = "The deterministic runtime failed this capture.";

/// What a capture reports: held captures are still extracting. As in the
/// product runtime, a host-structured capture whose extraction finished waits
/// at `awaiting_structuring` with its raw text and OCR projection; it never
/// completes by itself, and the host deletes it once it has stored them.
#[derive(Clone, Copy, PartialEq, Eq)]
enum CaptureState {
    Extracting,
    AwaitingStructuring,
    Completed,
    Cancelled(CancelledAt),
    Failed,
}

impl CaptureState {
    /// Whether the extraction finished, so its raw text and OCR projection are served.
    fn extracted(self) -> bool {
        matches!(
            self,
            Self::AwaitingStructuring | Self::Completed | Self::Cancelled(CancelledAt::Checkpoint)
        )
    }
}

/// The reads of what a capture makes, for their not-ready answers.
#[derive(Clone, Copy)]
enum CaptureRead {
    Raw,
    Ocr,
    Result,
    Structure,
}

/// The answer to a read of what the capture has not made. A host-structured
/// capture answers with the product runtime's codes; a runtime-structured
/// one keeps the fixture's own.
fn not_ready(host_structured: bool, read: CaptureRead) -> Response {
    if !host_structured {
        return api_error(409, "capture_not_terminal", "Capture has not finished.");
    }
    match read {
        CaptureRead::Raw => api_error(
            409,
            "raw_unavailable",
            "Raw extraction is not available yet.",
        ),
        CaptureRead::Ocr => api_error(
            409,
            "ocr_unavailable",
            "Canonical OCR projection is not available yet.",
        ),
        CaptureRead::Result => api_error(
            409,
            "result_unavailable",
            "Structured progressive result is not available.",
        ),
        CaptureRead::Structure => api_error(
            409,
            "invalid_capture_state",
            "host structuring requires a host-owned candidate",
        ),
    }
}

impl CaptureRecord {
    fn failure_details(&self) -> Value {
        json!({
            "code": self.failure, "message": CAPTURE_FAILURE_MESSAGE,
            "stage": "extraction", "retryable": false,
        })
    }

    /// Latches the checkpoint the first time a request sees a host-structured
    /// capture past the hold, so a hold applied later no longer moves it back.
    fn observe_extraction(&mut self, held: bool) {
        if self.host_structured && !held && self.failure.is_none() && self.cancelled.is_none() {
            self.checkpoint_reached = true;
        }
    }

    fn state(&self, held: bool) -> CaptureState {
        if let Some(at) = self.cancelled {
            CaptureState::Cancelled(at)
        } else if self.failure.is_some() {
            CaptureState::Failed
        } else if self.checkpoint_reached {
            CaptureState::AwaitingStructuring
        } else if held {
            CaptureState::Extracting
        } else if self.host_structured {
            // Past the hold even before a request latched it.
            CaptureState::AwaitingStructuring
        } else {
            CaptureState::Completed
        }
    }

    fn wire(&self, held: bool) -> Value {
        let (status, progress, sequence, updated_at, completed_at) = match self.state(held) {
            CaptureState::Extracting => ("extracting", 0.5, 0, CREATED_AT, None),
            CaptureState::AwaitingStructuring => {
                ("awaiting_structuring", 0.9, 1, COMPLETED_AT, None)
            }
            CaptureState::Completed => ("completed", 1.0, 1, COMPLETED_AT, Some(COMPLETED_AT)),
            CaptureState::Cancelled(CancelledAt::Extracting) => {
                ("cancelled", 0.5, 1, COMPLETED_AT, Some(COMPLETED_AT))
            }
            // The checkpoint was event 1; the cancellation is event 2.
            CaptureState::Cancelled(CancelledAt::Checkpoint) => {
                ("cancelled", 0.9, 2, COMPLETED_AT, Some(COMPLETED_AT))
            }
            CaptureState::Failed => ("failed", 0.5, 1, COMPLETED_AT, Some(COMPLETED_AT)),
        };
        let error = if self.state(held) == CaptureState::Failed {
            self.failure_details()
        } else {
            Value::Null
        };
        json!({
            "protocolVersion": "2",
            "captureId": self.capture_id,
            "ingestionId": self.ingestion_id,
            "kind": self.kind,
            "status": status,
            "progress": progress,
            "partialRevision": 0,
            "lastEventSequence": sequence,
            "source": self.source,
            "error": error,
            "createdAt": CREATED_AT,
            "updatedAt": updated_at,
            "completedAt": completed_at,
        })
    }
}

#[derive(Clone)]
struct InstallationRecord {
    installation_id: String,
    requirement_id: String,
}

#[derive(Clone)]
struct ModelInstallationRecord {
    installation_id: String,
    option_id: String,
}

impl ModelInstallationRecord {
    fn wire(&self) -> Value {
        json!({
            "installationId": self.installation_id,
            "optionId": self.option_id,
            "status": "completed",
            "progress": 1,
            "error": null,
            "createdAt": CREATED_AT,
            "updatedAt": COMPLETED_AT,
            "completedAt": COMPLETED_AT,
        })
    }
}

impl InstallationRecord {
    fn wire(&self) -> Value {
        json!({
            "installationId": self.installation_id,
            "requirementId": self.requirement_id,
            "status": "completed",
            "progress": 1,
            "error": null,
            "createdAt": CREATED_AT,
            "updatedAt": COMPLETED_AT,
            "completedAt": COMPLETED_AT,
        })
    }
}

#[derive(Clone)]
struct IdempotencyRecord {
    fingerprint: String,
    resource_id: String,
}

pub struct FixtureState {
    settings: FixtureSettings,
    next_capture: AtomicUsize,
    next_ingestion: AtomicUsize,
    next_installation: AtomicUsize,
    next_model_installation: AtomicUsize,
    captures: Mutex<HashMap<String, CaptureRecord>>,
    capture_idempotency: Mutex<HashMap<String, IdempotencyRecord>>,
    ingestions: Mutex<HashMap<String, IngestionRecord>>,
    ingestion_idempotency: Mutex<HashMap<String, IdempotencyRecord>>,
    installations: Mutex<HashMap<String, InstallationRecord>>,
    installation_idempotency: Mutex<HashMap<String, IdempotencyRecord>>,
    // Catalog ids whose installation has been removed. The catalog starts installed.
    uninstalled: Mutex<HashSet<String>>,
    model_installations: Mutex<HashMap<String, ModelInstallationRecord>>,
    model_installation_idempotency: Mutex<HashMap<String, IdempotencyRecord>>,
}

impl FixtureState {
    pub fn new(settings: FixtureSettings) -> Self {
        Self {
            settings,
            next_capture: AtomicUsize::new(1),
            next_ingestion: AtomicUsize::new(1),
            next_installation: AtomicUsize::new(1),
            next_model_installation: AtomicUsize::new(1),
            captures: Mutex::new(HashMap::new()),
            capture_idempotency: Mutex::new(HashMap::new()),
            ingestions: Mutex::new(HashMap::new()),
            ingestion_idempotency: Mutex::new(HashMap::new()),
            installations: Mutex::new(HashMap::new()),
            installation_idempotency: Mutex::new(HashMap::new()),
            uninstalled: Mutex::new(HashSet::new()),
            model_installations: Mutex::new(HashMap::new()),
            model_installation_idempotency: Mutex::new(HashMap::new()),
        }
    }

    pub fn route(&self, request: Request) -> Response {
        // Resolved before the answer, so a delete still names the capture it removed.
        let capture_id = self.issued_capture(&request.path);
        let response = match (request.method.as_str(), request.path.as_str()) {
            ("GET", "/v2/health/ready") => self.ready(),
            ("GET", "/v2/runtime/requirements") => self.requirements(),
            ("GET", "/v2/runtime/structuring-model-options") => self.model_options(),
            ("GET", "/v2/runtime/installations") => self.list_installations(),
            ("POST", "/v2/runtime/installations") => self.create_installation(&request),
            ("POST", "/v2/runtime/structuring-model-installations") => {
                self.create_model_installation(&request)
            }
            ("GET", "/v2/captures/by-client-request-id")
            | ("DELETE", "/v2/captures/by-client-request-id") => self.capture_by_request(&request),
            ("POST", "/v2/captures") => self.create_capture(&request),
            ("POST", "/v2/ingestions") => self.open_ingestion(&request),
            _ if request.path.starts_with("/v2/ingestions/") => self.route_ingestion(&request),
            _ if request.path.starts_with("/v2/runtime/installations/") => {
                self.route_installation(&request)
            }
            _ if request
                .path
                .starts_with("/v2/runtime/structuring-model-installations/") =>
            {
                self.route_model_installation(&request)
            }
            _ if request.path.starts_with("/v2/runtime/requirements/") => {
                self.route_requirement(&request)
            }
            _ if request.path.starts_with("/v2/captures/") => self.route_capture(&request),
            _ => api_error(404, "not_found", "Resource was not found."),
        };
        match capture_id {
            Some(capture_id) => response.for_capture(&capture_id),
            None => response,
        }
    }

    fn ready(&self) -> Response {
        Response::json(
            200,
            json!({
                "ready": true,
                "service": "capture-runtime",
                "apiVersion": API_VERSION,
                "runtimeVersion": RUNTIME_VERSION,
                "captureDocumentSchemaVersion": SCHEMA_VERSION,
                "contractSetVersion": "2",
                "ocrCompute": {
                    "apiVersion": API_VERSION,
                    "schemaVersion": "1",
                    "service": "capture-runtime",
                    "runtimeVersion": RUNTIME_VERSION,
                    "contractSetVersion": "2",
                    "contractSetSha256": sha256_hex(b"deterministic-ocr-contract"),
                    "workerSha256": sha256_hex(b"deterministic-ocr-worker"),
                    "mode": "cpu-fallback",
                    "adapterClass": "unknown",
                    "reasonCode": "no_compatible_gpu",
                    "userNoticeRequired": true,
                    "noticeCode": "ocr_cpu_fallback",
                },
                "capabilities": {
                    "captureKinds": ["pdf", "image", "recording"],
                    "structuringModes": ["runtime", "host"],
                    "supportsCancellation": true,
                    "supportsRawDiagnostics": true,
                    "maxUploadBytes": self.settings.max_upload_bytes,
                    "maxChunkBytes": ingestions::MAX_CHUNK_BYTES,
                    "checkpointIntervalMs": 300_000,
                    "heartbeatIntervalMs": 5_000,
                    "stallTimeoutMs": 90_000,
                    "supportsProgressiveRecording": true,
                },
                "message": null,
            }),
        )
    }

    fn requirements(&self) -> Response {
        let uninstalled = self.uninstalled.lock().ok();
        let items = [
            "text-recognition",
            "speech-recognition",
            "speech-recognition-high-accuracy",
            "speaker-diarization",
            "vertical-japanese-reader",
            "structuring-runtime",
            "structuring-model",
        ]
        .into_iter()
        .filter_map(|requirement_id| {
            let status = if uninstalled
                .as_ref()
                .is_some_and(|ids| ids.contains(requirement_id))
            {
                "installable"
            } else {
                "ready"
            };
            known_requirement(requirement_id, status)
        })
        .collect::<Vec<_>>();
        Response::json(200, json!({ "items": items }))
    }

    fn route_requirement(&self, request: &Request) -> Response {
        let relative = request.path.trim_start_matches("/v2/runtime/requirements/");
        if let Some(requirement_id) = relative.strip_suffix("/installation") {
            return if request.method == "DELETE" {
                self.uninstall_requirement(requirement_id)
            } else {
                api_error(404, "not_found", "Resource was not found.")
            };
        }
        api_error(404, "not_found", "Resource was not found.")
    }

    fn uninstall_requirement(&self, requirement_id: &str) -> Response {
        // The real route returns the requirement with status installable, including
        // a repeat after it is already not installed. This fixture has no disabled
        // set, no non-terminal installation or capture, and no separate
        // "not an engine" flag, so it does not answer 409 or 422.
        let Some(body) = known_requirement(requirement_id, "installable") else {
            return api_error(
                404,
                "requirement_not_found",
                "Runtime requirement was not found.",
            );
        };
        if let Ok(mut uninstalled) = self.uninstalled.lock() {
            uninstalled.insert(requirement_id.to_owned());
        }
        Response::json(200, body)
    }

    fn model_options(&self) -> Response {
        Response::json(
            200,
            json!({
                "catalogSha256": "a".repeat(64),
                "items": [
                    model_option("qwen3.5-0.8b-v1", "Qwen 3.5 0.8B", "qwen3.5:0.8b", "active"),
                    model_option("qwen3.5-2b-v1", "Qwen 3.5 2B", "qwen3.5:2b", "not-installed"),
                    model_option("qwen3.5-4b-v1", "Qwen 3.5 4B", "qwen3.5:4b", "not-installed"),
                ],
            }),
        )
    }

    fn create_capture(&self, request: &Request) -> Response {
        let mut payload = match json_payload(request) {
            Ok(payload) => payload,
            Err(response) => return response,
        };
        if let Err(message) = normalize_start(&mut payload) {
            return validation_error(message);
        }
        let ingestion = self.ingestions.lock().ok().and_then(|items| {
            payload["ingestionId"]
                .as_str()
                .and_then(|id| items.get(id).cloned())
        });
        let recording = ingestion
            .as_ref()
            .is_some_and(|item| item.kind == "recording");
        let key = match matching_request_key(request, &payload, false) {
            Ok(key) => key,
            Err(response) => return response,
        };
        if !matches!(
            payload["structuringMode"].as_str(),
            Some("host" | "runtime")
        ) || payload
            .get("startPolicy")
            .is_some_and(|value| value != "eager")
        {
            return validation_error("Capture start metadata is invalid.");
        }
        let strict = match payload.get("requireSpeechRecognitionGpu") {
            None => false,
            Some(Value::Bool(value)) => *value,
            _ => return validation_error("requireSpeechRecognitionGpu must be a boolean."),
        };
        payload["requireSpeechRecognitionGpu"] = json!(strict);
        // Compare ingestion identity separately from the normalized settings.
        let fields = payload.as_object_mut().expect("validated capture metadata");
        let Some(Value::String(ingestion_id)) = fields.remove("ingestionId") else {
            return validation_error("ingestionId is required.");
        };
        fields.entry("protocolVersion").or_insert(json!("2"));
        fields.entry("startPolicy").or_insert(json!("eager"));
        fields.entry("identifySpeakers").or_insert(json!(false));
        for name in [
            "expectedTerms",
            "spokenLanguage",
            "targetLanguage",
            "pdfPageNumbers",
        ] {
            if fields.get(name).is_some_and(Value::is_null) {
                fields.remove(name);
            }
        }
        // A replay may outlive its ingestion. Always validate the terms themselves.
        let kind = ingestion.as_ref().map(|item| item.kind.as_str());
        let expected_term_count = match validate_expected_terms(&mut payload, kind) {
            Ok(count) => count,
            Err(message) => return validation_error(message),
        };
        let fingerprint = sha256_hex(&serde_json::to_vec(&payload).unwrap_or_default());
        let Ok(mut keys) = self.capture_idempotency.lock() else {
            return api_error(500, "runtime_unavailable", "Capture state is unavailable.");
        };
        if let Some(existing) = keys.get(&key) {
            if existing.fingerprint != fingerprint {
                return api_error(
                    409,
                    "idempotency_conflict",
                    "Capture request metadata conflicts.",
                );
            }
            return self.replay_capture(&existing.resource_id, &ingestion_id, ingestion.as_ref());
        }
        let Some(ingestion) = ingestion else {
            return api_error(404, "ingestion_not_found", "Ingestion was not found.");
        };

        if ingestion.finalized_sha256.is_none() {
            return api_error(409, "invalid_capture_state", "Ingestion must be finalized.");
        }
        let source = ingestion_source(&ingestion);
        let mut raw = build_raw_capture(&source, &ingestion.kind, &ingestion.content);
        if let Some(count) = expected_term_count {
            raw["extractionEngine"]["expectedTermCount"] = json!(count);
        }
        if let Some(pages) = payload
            .get("pdfPageNumbers")
            .filter(|value| !value.is_null())
        {
            let pages = pages.as_array().expect("validated page numbers");
            let page_count = raw["segments"].as_array().map_or(0, Vec::len) as u64;
            let last_page = pages.last().and_then(Value::as_u64).unwrap_or_default();
            if ingestion.kind != "pdf" || last_page > page_count {
                return validation_error("pdfPageNumbers must select ascending source PDF pages.");
            }
            let segments = raw["segments"].as_array_mut().expect("raw segments");
            segments.retain(|segment| pages.contains(&segment["locator"]["page"]));
            for (order, segment) in segments.iter_mut().enumerate() {
                segment["order"] = json!(order);
            }
            raw["sourceText"] = json!(segments
                .iter()
                .filter_map(|segment| segment["text"].as_str())
                .collect::<Vec<_>>()
                .join("\n"));
        }
        let target_language = payload.get("targetLanguage").and_then(Value::as_str);
        let capture_id = format!(
            "capture-{}",
            self.next_capture.fetch_add(1, Ordering::Relaxed)
        );
        // The fixture extracts at once. A runtime-structured capture is also
        // structured at once; a host-structured one waits at the checkpoint.
        let control = match self.settings.capture_control.current() {
            Ok(control) => control,
            Err(message) => return api_error(500, "runtime_unavailable", &message),
        };
        let held = control.hold_captures;
        let mut record = CaptureRecord {
            capture_id: capture_id.clone(),
            ingestion_id: ingestion.ingestion_id,
            kind: ingestion.kind,
            source,
            result: build_result(&raw, target_language),
            raw,
            host_structured: payload["structuringMode"] == "host",
            checkpoint_reached: false,
            cancelled: None,
            failure: match (strict, recording, control.fail_captures) {
                (true, false, _) => Some("invalid_speech_recognition_gpu_requirement"),
                (true, true, true) => Some("speech_recognition_gpu_unavailable"),
                (_, _, true) => Some(CAPTURE_FAILURE_CODE),
                _ => None,
            },
        };
        record.observe_extraction(held);
        let Ok(mut captures) = self.captures.lock() else {
            return api_error(500, "runtime_unavailable", "Capture state is unavailable.");
        };
        captures.insert(capture_id.clone(), record.clone());
        keys.insert(
            key,
            IdempotencyRecord {
                fingerprint,
                resource_id: capture_id,
            },
        );
        // The creation names the capture it issued, so the request log can
        // tell which capture a successful create made.
        Response::json(202, record.wire(held)).for_capture(&record.capture_id)
    }

    /// The capture a request under `/v2/captures/{captureId}` is about, when
    /// the fixture issued it; never an id taken from the path's shape alone.
    fn issued_capture(&self, path: &str) -> Option<String> {
        let relative = path.strip_prefix("/v2/captures/")?;
        let capture_id = relative.split('/').next()?;
        self.captures
            .lock()
            .ok()?
            .contains_key(capture_id)
            .then(|| capture_id.to_owned())
    }

    fn route_capture(&self, request: &Request) -> Response {
        let relative = request.path.trim_start_matches("/v2/captures/");
        let (capture_id, suffix) = relative.split_once('/').unwrap_or((relative, ""));
        let control = match self.settings.capture_control.current() {
            Ok(control) => control,
            Err(message) => return api_error(500, "runtime_unavailable", &message),
        };
        let held = control.hold_captures;
        let Ok(mut captures) = self.captures.lock() else {
            return api_error(500, "runtime_unavailable", "Capture state is unavailable.");
        };
        let Some(record) = captures.get_mut(capture_id) else {
            return api_error(404, "capture_not_found", "Capture job was not found.");
        };
        // A refused request answers without the capture's state, so it saw no
        // checkpoint and latches none, and it leaves the capture unchanged.
        match (request.method.as_str(), suffix) {
            ("GET", "") if control.capture_status_unavailable => {
                return api_error(
                    503,
                    "runtime_unavailable",
                    "Capture status is temporarily unavailable.",
                )
            }
            ("DELETE", "") if control.delete_unavailable => {
                return api_error(
                    503,
                    "runtime_unavailable",
                    "Capture deletion is temporarily unavailable.",
                )
            }
            _ => {}
        }
        record.observe_extraction(held);
        let host_structured = record.host_structured;
        let not_made = move |read| not_ready(host_structured, read);
        let state = record.state(held);
        match (request.method.as_str(), suffix) {
            ("GET", "") => Response::json(200, record.wire(held)),
            ("POST", "cancel") => {
                // A capture that has not ended (held running, or waiting at the
                // checkpoint) is ended by the cancel.
                match state {
                    CaptureState::Extracting => record.cancelled = Some(CancelledAt::Extracting),
                    CaptureState::AwaitingStructuring => {
                        record.cancelled = Some(CancelledAt::Checkpoint);
                    }
                    _ => {}
                }
                Response::json(200, record.wire(held))
            }
            ("GET", "raw") if !state.extracted() => not_made(CaptureRead::Raw),
            // A host-structured capture never has a result here, and the
            // runtime refuses to structure it.
            ("GET", "result") if state != CaptureState::Completed => not_made(CaptureRead::Result),
            ("POST", "structure") if state != CaptureState::Completed => {
                not_made(CaptureRead::Structure)
            }
            ("GET", "raw") => Response::json(200, record.raw.clone()),
            ("GET", "result") => Response::json(
                200,
                json!({
                    "operation": record.wire(held), "raw": record.raw, "result": record.result,
                }),
            ),
            ("POST", "structure") => Response::json(200, record.result.clone()),
            ("GET", "ocr") if record.kind != "recording" && state == CaptureState::Failed => {
                Response::json(200, build_failed_ocr(record))
            }
            ("GET", "ocr") if !state.extracted() => not_made(CaptureRead::Ocr),
            ("GET", "ocr") if record.kind != "recording" => Response::json(200, build_ocr(record)),
            // A recording has no OCR projection, and asking writes nothing.
            ("GET", "ocr") => api_error(
                409,
                "ocr_unavailable",
                "Canonical OCR projection is not available.",
            ),
            ("GET", "partial") if record.failure == Some("speech_recognition_gpu_unavailable") => {
                api_error(
                    409,
                    "partial_unavailable",
                    "No partial transcript is available.",
                )
            }
            ("GET", "partial") if record.kind == "recording" => {
                // A held recording has heard its first segment so far.
                let all = record.raw["segments"]
                    .as_array()
                    .cloned()
                    .unwrap_or_default();
                let heard = if state == CaptureState::Failed {
                    Vec::new()
                } else if state == CaptureState::Extracting {
                    all.into_iter().take(1).collect::<Vec<_>>()
                } else {
                    all
                };
                let text = heard
                    .iter()
                    .filter_map(|segment| segment["text"].as_str())
                    .collect::<Vec<_>>()
                    .join("\n");
                Response::json(
                    200,
                    json!({
                        "protocolVersion": "2", "captureId": capture_id, "source": record.source,
                        "revision": 0, "coveredUntilMs": heard.len() * 1000,
                        "segments": heard, "sourceText": text,
                        "extractionEngine": record.raw["extractionEngine"], "updatedAt": COMPLETED_AT,
                    }),
                )
            }
            ("GET", "events") => {
                let cursor = match request.headers.get("last-event-id") {
                    None => -1,
                    Some(value) => match value.parse::<i64>() {
                        Ok(value) if value >= -1 => value,
                        _ => {
                            return validation_error(
                                "Last-Event-ID must be an integer of at least -1.",
                            )
                        }
                    },
                };
                let events: &[(&str, &str)] = match state {
                    // A held capture has no event yet.
                    CaptureState::Extracting => &[],
                    // The stream of a host-structured capture ends at its checkpoint.
                    CaptureState::AwaitingStructuring => &[("checkpoint", "awaiting_structuring")],
                    CaptureState::Completed => &[("completed", "completed")],
                    CaptureState::Cancelled(CancelledAt::Extracting) => {
                        &[("cancelled", "cancelled")]
                    }
                    // A cancel at the checkpoint is the event after the checkpoint's.
                    CaptureState::Cancelled(CancelledAt::Checkpoint) => &[
                        ("checkpoint", "awaiting_structuring"),
                        ("cancelled", "cancelled"),
                    ],
                    CaptureState::Failed => &[("failed", "failed")],
                };
                // The last event says what the capture status says; progress
                // never goes back, and only a failure carries an error.
                let operation = record.wire(held);
                let stream = (1_i64..)
                    .zip(events)
                    .filter(|(sequence, _)| *sequence > cursor)
                    .map(|(sequence, (event_type, stage))| {
                        let event = json!({
                            "protocolVersion": "2", "eventId": format!("{capture_id}-{stage}"),
                            "sequence": sequence, "captureId": capture_id, "kind": record.kind,
                            "eventType": event_type, "stage": stage,
                            "progress": operation["progress"], "partialRevision": 0,
                            "segments": [], "error": operation["error"], "createdAt": COMPLETED_AT,
                        });
                        format!("id: {sequence}\nevent: {event_type}\ndata: {event}\n\n")
                    })
                    .collect::<String>();
                Response::event_stream(stream)
            }
            ("DELETE", "") => {
                let ingestion_id = record.ingestion_id.clone();
                captures.remove(capture_id);
                let remove_ingestion = !captures
                    .values()
                    .any(|record| record.ingestion_id == ingestion_id);
                drop(captures);
                if let Ok(mut keys) = self.capture_idempotency.lock() {
                    keys.retain(|_, entry| entry.resource_id != capture_id);
                }
                if remove_ingestion {
                    self.route_ingestion(&Request {
                        method: "DELETE".into(),
                        path: format!("/v2/ingestions/{ingestion_id}"),
                        headers: HashMap::new(),
                        body: Vec::new(),
                    });
                }
                Response::empty(204)
            }
            _ => api_error(404, "not_found", "Resource was not found."),
        }
    }

    fn capture_by_request(&self, request: &Request) -> Response {
        let key = match required_idempotency_key(request) {
            Ok(key) => key,
            Err(response) => return response,
        };
        let Ok(keys) = self.capture_idempotency.lock() else {
            return api_error(500, "runtime_unavailable", "Capture state is unavailable.");
        };
        let Some(entry) = keys.get(&key) else {
            return api_error(404, "capture_not_found", "Capture job was not found.");
        };
        let capture_id = entry.resource_id.clone();
        drop(keys);
        self.route_capture(&Request {
            method: request.method.clone(),
            path: format!("/v2/captures/{capture_id}"),
            headers: HashMap::new(),
            body: Vec::new(),
        })
        .for_capture(&capture_id)
    }

    fn replay_capture(
        &self,
        capture_id: &str,
        ingestion_id: &str,
        replacement: Option<&IngestionRecord>,
    ) -> Response {
        let held = match self.settings.capture_control.current() {
            Ok(control) => control.hold_captures,
            Err(message) => return api_error(500, "runtime_unavailable", &message),
        };
        let mut captures = self.captures.lock().ok();
        match captures
            .as_mut()
            .and_then(|items| items.get_mut(capture_id))
        {
            Some(record) if ingestion_id != record.ingestion_id => {
                let matches = replacement.is_some_and(|item| {
                    item.finalized_sha256.is_some()
                        && item.kind == record.kind
                        && ingestion_source(item) == record.source
                });
                if matches {
                    api_error(
                        409,
                        "capture_ingestion_mismatch",
                        "Capture ingestion differs.",
                    )
                } else {
                    api_error(409, "idempotency_conflict", "Capture source conflicts.")
                }
            }
            Some(record) => {
                record.observe_extraction(held);
                Response::json(202, record.wire(held)).for_capture(capture_id)
            }
            None => api_error(404, "capture_not_found", "Capture job was not found."),
        }
    }

    fn create_installation(&self, request: &Request) -> Response {
        let key = match required_idempotency_key(request) {
            Ok(key) => key,
            Err(response) => return response,
        };
        let payload: Value = match serde_json::from_slice(&request.body) {
            Ok(payload) => payload,
            Err(_) => return validation_error("Request body must be valid JSON."),
        };
        let requirement_id = payload.get("requirementId").and_then(Value::as_str);
        // As in the runtime: the model is installed through model installation.
        if requirement_id == Some("structuring-model") {
            return validation_error(
                "structuring-model is installed through structuring model installation.",
            );
        }
        if !requirement_id.is_some_and(valid_requirement_id)
            || payload.get("consent").and_then(Value::as_bool) != Some(true)
        {
            return validation_error("Runtime installation payload is invalid.");
        }
        let requirement_id = requirement_id.unwrap_or_default().to_owned();
        let fingerprint = sha256_hex(&request.body);
        if let Some(existing) = self
            .installation_idempotency
            .lock()
            .ok()
            .and_then(|items| items.get(&key).cloned())
        {
            if existing.fingerprint != fingerprint {
                return api_error(
                    409,
                    "idempotency_conflict",
                    "Idempotency key was already used with a different request.",
                );
            }
            return self.installation_response(&existing.resource_id, 202);
        }
        let installation_id = format!(
            "installation-{}",
            self.next_installation.fetch_add(1, Ordering::Relaxed)
        );
        let record = InstallationRecord {
            installation_id: installation_id.clone(),
            requirement_id,
        };
        if let Ok(mut installations) = self.installations.lock() {
            installations.insert(installation_id.clone(), record.clone());
        }
        if let Ok(mut items) = self.installation_idempotency.lock() {
            items.insert(
                key,
                IdempotencyRecord {
                    fingerprint,
                    resource_id: installation_id,
                },
            );
        }
        Response::json(202, record.wire())
    }

    fn create_model_installation(&self, request: &Request) -> Response {
        let key = match required_idempotency_key(request) {
            Ok(key) => key,
            Err(response) => return response,
        };
        let payload: Value = match serde_json::from_slice(&request.body) {
            Ok(payload) => payload,
            Err(_) => return validation_error("Request body must be valid JSON."),
        };
        let option_id = payload.get("optionId").and_then(Value::as_str);
        if !option_id.is_some_and(valid_model_option_id)
            || payload.get("consent").and_then(Value::as_bool) != Some(true)
        {
            return validation_error("Runtime model installation payload is invalid.");
        }
        let fingerprint = sha256_hex(&request.body);
        if let Some(existing) = self
            .model_installation_idempotency
            .lock()
            .ok()
            .and_then(|items| items.get(&key).cloned())
        {
            if existing.fingerprint != fingerprint {
                return api_error(
                    409,
                    "idempotency_conflict",
                    "Idempotency key was already used with a different request.",
                );
            }
            return self.model_installation_response(&existing.resource_id, 202);
        }
        let installation_id = format!(
            "model-installation-{}",
            self.next_model_installation.fetch_add(1, Ordering::Relaxed)
        );
        let record = ModelInstallationRecord {
            installation_id: installation_id.clone(),
            option_id: option_id.unwrap_or_default().to_owned(),
        };
        if let Ok(mut installations) = self.model_installations.lock() {
            installations.insert(installation_id.clone(), record.clone());
        }
        if let Ok(mut items) = self.model_installation_idempotency.lock() {
            items.insert(
                key,
                IdempotencyRecord {
                    fingerprint,
                    resource_id: installation_id,
                },
            );
        }
        Response::json(202, record.wire())
    }

    fn list_installations(&self) -> Response {
        let mut items = self
            .installations
            .lock()
            .map(|installations| {
                installations
                    .values()
                    .map(InstallationRecord::wire)
                    .collect()
            })
            .unwrap_or_else(|_| Vec::<Value>::new());
        items.sort_by_key(|item| {
            item.get("installationId")
                .and_then(Value::as_str)
                .unwrap_or_default()
                .to_owned()
        });
        Response::json(200, json!({ "items": items }))
    }

    fn route_installation(&self, request: &Request) -> Response {
        let relative = request
            .path
            .trim_start_matches("/v2/runtime/installations/");
        if let Some(installation_id) = relative.strip_suffix("/cancel") {
            return if request.method == "POST" {
                self.installation_response(installation_id, 200)
            } else {
                api_error(404, "not_found", "Resource was not found.")
            };
        }
        if request.method == "GET" && !relative.contains('/') {
            return self.installation_response(relative, 200);
        }
        api_error(404, "not_found", "Resource was not found.")
    }

    fn route_model_installation(&self, request: &Request) -> Response {
        let installation_id = request
            .path
            .trim_start_matches("/v2/runtime/structuring-model-installations/");
        if request.method == "GET" && !installation_id.contains('/') {
            return self.model_installation_response(installation_id, 200);
        }
        api_error(404, "not_found", "Resource was not found.")
    }

    fn model_installation_response(&self, installation_id: &str, status: u16) -> Response {
        let record = self
            .model_installations
            .lock()
            .ok()
            .and_then(|items| items.get(installation_id).cloned());
        match record {
            Some(record) => Response::json(status, record.wire()),
            None => api_error(
                404,
                "installation_not_found",
                "Model installation job was not found.",
            ),
        }
    }

    fn installation_response(&self, installation_id: &str, status: u16) -> Response {
        let record = self
            .installations
            .lock()
            .ok()
            .and_then(|items| items.get(installation_id).cloned());
        match record {
            Some(record) => Response::json(status, record.wire()),
            None => api_error(
                404,
                "installation_not_found",
                "Installation job was not found.",
            ),
        }
    }
}

fn build_raw_capture(source: &Value, source_kind: &str, content: &[u8]) -> Value {
    let text = fixture_text(
        content,
        source_kind,
        source["sha256"].as_str().unwrap_or_default(),
    );
    let parts = if source_kind == "recording" {
        text.split('|')
    } else {
        text.split('\x0c')
    }
    .map(str::trim)
    .filter(|value| !value.is_empty())
    .map(str::to_owned)
    .collect::<Vec<_>>();
    let segments = parts
        .iter()
        .enumerate()
        .map(|(index, text)| {
            json!({
                "segmentId": format!("segment-{}", index + 1),
                "order": index,
                "locator": if source_kind == "recording" {
                    json!({ "kind": "time", "startMs": index * 1000, "endMs": (index + 1) * 1000 })
                } else {
                    json!({ "kind": "page", "page": index + 1 })
                },
                "text": text,
            })
        })
        .collect::<Vec<_>>();
    let (engine, model) = if source_kind == "recording" {
        ("speech-recognition", "deterministic-speech-v1")
    } else {
        ("text-recognition", "deterministic-ocr-v1")
    };
    json!({
        "schemaVersion": SCHEMA_VERSION,
        "diagnosticOnly": true,
        "source": source,
        "segments": segments,
        "sourceText": parts.join("\n"),
        "extractionEngine": {
            "engine": engine,
            "model": model,
            "digest": engine_digest(engine, model),
            "device": "fake",
        },
        "warnings": [],
        "createdAt": CREATED_AT,
    })
}

/// The OCR projection of a failed capture: every page failed, nothing recognized.
fn build_failed_ocr(record: &CaptureRecord) -> Value {
    let mut projection = build_ocr(record);
    let failure = record.failure_details();
    if let Some(pages) = projection["pages"].as_array_mut() {
        for page in pages {
            let mut failed = json!({
                "page": page["page"], "status": "failed", "raster": page["raster"],
                "provenance": page["provenance"], "failure": failure,
            });
            std::mem::swap(page, &mut failed);
        }
    }
    projection["status"] = json!("failed");
    projection["failure"] = failure;
    projection
}

fn build_ocr(record: &CaptureRecord) -> Value {
    let provenance = json!({
        "status": "resolved", "engine": "text-recognition",
        "model": record.raw["extractionEngine"]["model"],
        "modelDigest": record.raw["extractionEngine"]["digest"],
        "device": "fake", "profileId": "deterministic-ocr-v1",
        "profileSpecSha256": sha256_hex(b"deterministic-ocr-profile"),
    });
    let pages = record.raw["segments"]
        .as_array()
        .expect("raw segments")
        .iter()
        .map(|segment| {
            json!({
                "page": segment["locator"]["page"], "status": "recognized",
                "raster": { "width": 1, "height": 1, "scale": 1.0, "coordinateSystem": "pixel" },
                "text": segment["text"], "boxes": [], "confidence": 0.0,
                "provenance": provenance, "failure": null,
            })
        })
        .collect::<Vec<_>>();
    json!({
        "apiVersion": API_VERSION, "schemaVersion": "3", "captureId": record.capture_id,
        "status": "completed", "source": record.source, "processedPageCount": pages.len(), "pages": pages,
        "runtimeVersion": RUNTIME_VERSION, "contractSetSha256": sha256_hex(b"deterministic-ocr-contract"),
        "provenance": provenance, "warnings": [], "failure": null, "createdAt": CREATED_AT,
    })
}

fn build_result(raw: &Value, target_language: Option<&str>) -> Value {
    let raw_segments = raw["segments"].as_array().cloned().unwrap_or_default();
    let blocks = raw_segments
        .iter()
        .enumerate()
        .map(|(index, segment)| {
            let source_text = segment["text"].as_str().unwrap_or_default();
            let target_text = target_language
                .map(|language| format!("[{language}] {source_text}"))
                .unwrap_or_else(|| source_text.into());
            json!({
                "blockId": format!("block-{}", index + 1),
                "order": index,
                "type": if segment["locator"]["kind"] == "time" { "transcript" } else { "paragraph" },
                "sourceSegmentId": segment["segmentId"],
                "locator": segment["locator"],
                "sourceText": source_text,
                "targetText": target_text,
            })
        })
        .collect::<Vec<_>>();
    let target_text = blocks
        .iter()
        .filter_map(|block| block["targetText"].as_str())
        .collect::<Vec<_>>()
        .join("\n");
    json!({
        "schemaVersion": SCHEMA_VERSION,
        "source": raw["source"],
        "rawSegments": raw_segments,
        "blocks": blocks,
        "sourceText": raw["sourceText"],
        "targetText": target_text,
        "extractionEngine": raw["extractionEngine"],
        "structuringEngine": {
            "engine": "fake-structurer",
            "model": "deterministic-structure-v1",
            "digest": engine_digest("fake-structurer", "deterministic-structure-v1"),
            "device": "fake",
        },
        "warnings": raw["warnings"],
        "createdAt": raw["createdAt"],
        "completedAt": COMPLETED_AT,
    })
}

fn ingestion_source(ingestion: &IngestionRecord) -> Value {
    json!({
        "sha256": ingestion.finalized_sha256,
        "fileName": ingestion.file_name,
        "mediaType": ingestion.media_type,
        "bytes": ingestion.total_bytes,
    })
}

fn speaker_flag(value: &Value) -> Result<bool, &'static str> {
    Ok(match value {
        Value::Bool(flag) => *flag,
        Value::Number(number) if number.as_f64() == Some(1.0) => true,
        Value::Number(number) if number.as_f64() == Some(0.0) => false,
        Value::String(text) => match text.to_ascii_lowercase().as_str() {
            "1" | "true" | "on" | "yes" | "y" | "t" => true,
            "0" | "false" | "off" | "no" | "n" | "f" => false,
            _ => return Err("Invalid identifySpeakers value."),
        },
        _ => return Err("Invalid identifySpeakers value."),
    })
}

fn normalize_pages(value: &mut Value) -> Result<(), &'static str> {
    let pages = value
        .as_array_mut()
        .ok_or("pdfPageNumbers must be an array.")?;
    let mut previous = 0;
    if !(1..=500).contains(&pages.len()) {
        return Err("Select 1 to 500 pages.");
    }
    for page in pages {
        let number = match page {
            Value::String(text) => text.trim().parse::<u64>().unwrap_or_default(),
            Value::Bool(flag) => u64::from(*flag),
            Value::Number(n) if n.is_f64() => {
                let number = n.as_f64().unwrap_or_default();
                if number.fract() != 0.0 {
                    return Err("Page numbers must be integers.");
                }
                number as u64
            }
            _ => page.as_u64().unwrap_or_default(),
        };
        *page = json!(number);
        if number <= previous {
            return Err("Page numbers must be positive and ascending.");
        }
        previous = number;
    }
    Ok(())
}

fn normalize_start(payload: &mut Value) -> Result<(), &'static str> {
    let fields = payload.as_object_mut().ok_or("Invalid start payload.")?;
    for (name, value) in fields {
        match name.as_str() {
            "clientRequestId" | "ingestionId" | "targetLanguage" => {
                if name == "targetLanguage" && value.is_null() {
                    continue;
                }
                let text = value.as_str().ok_or("Expected a string.")?.trim();
                if text.is_empty() || (name == "targetLanguage" && text.chars().count() > 64) {
                    return Err("Invalid capture identifier or target language.");
                }
                *value = json!(text);
            }
            "spokenLanguage" => {
                if !value.is_null()
                    && !matches!(
                        value.as_str(),
                        Some(
                            "zh" | "yue"
                                | "en"
                                | "ja"
                                | "ko"
                                | "fr"
                                | "de"
                                | "it"
                                | "pt"
                                | "ru"
                                | "es"
                        )
                    )
                {
                    return Err("Invalid spoken language.");
                }
            }
            "identifySpeakers" => {
                *value = json!(speaker_flag(value)?);
            }
            "pdfPageNumbers" if !value.is_null() => normalize_pages(value)?,
            "protocolVersion"
            | "structuringMode"
            | "startPolicy"
            | "expectedTerms"
            | "pdfPageNumbers"
            | "requireSpeechRecognitionGpu" => {}
            _ => return Err("Unknown capture start field."),
        }
    }
    if payload.get("clientRequestId").is_none() {
        return Err("clientRequestId is required.");
    }
    Ok(())
}

fn validate_expected_terms(
    payload: &mut Value,
    kind: Option<&str>,
) -> Result<Option<usize>, &'static str> {
    let value = &payload["expectedTerms"];
    if value.is_null() {
        if let Some(fields) = payload.as_object_mut() {
            fields.remove("expectedTerms");
        }
        return Ok(None);
    }
    if kind.is_some_and(|kind| kind != "recording")
        || !(payload["spokenLanguage"].is_null() || payload["spokenLanguage"] == "zh")
    {
        return Err("Expected terms are only valid for Chinese recordings.");
    }
    let terms = value
        .as_array()
        .filter(|terms| (1..=20).contains(&terms.len()))
        .ok_or("Expected terms must be an array of 1 to 20 strings.")?;
    // Terms are checked as sent, never trimmed, like the runtime's validator.
    let mut seen = HashSet::new();
    for term in terms {
        let term = term.as_str().unwrap_or_default();
        if !(1..=64).contains(&term.chars().count())
            || term.trim() != term
            || term.chars().any(|character| {
                character.is_control() || matches!(character, '\u{2028}' | '\u{2029}')
            })
            || !seen.insert(term)
        {
            return Err(
                "Expected terms must be unique strings of 1 to 64 characters without surrounding whitespace, control characters or line breaks.",
            );
        }
    }
    Ok(Some(terms.len()))
}

fn validation_error(message: &str) -> Response {
    api_error_details(
        422,
        "validation_error",
        "Request validation failed.",
        json!({
            "issues": [{
                "location": ["body"],
                "message": message,
                "type": "value_error",
            }]
        }),
    )
}

fn json_payload(request: &Request) -> Result<Value, Response> {
    if !request
        .headers
        .get("content-type")
        .is_some_and(|value| value.split(';').next() == Some("application/json"))
    {
        return Err(validation_error("Request body must be application/json."));
    }
    let payload: Value = serde_json::from_slice(&request.body)
        .map_err(|_| validation_error("Request body must be valid JSON."))?;
    if !payload.is_object()
        || payload
            .get("protocolVersion")
            .is_some_and(|value| value != "2")
    {
        return Err(validation_error(
            "Request must be a protocol version 2 object.",
        ));
    }
    Ok(payload)
}

fn matching_request_key(
    request: &Request,
    payload: &Value,
    progressive_audio: bool,
) -> Result<String, Response> {
    // Only progressive ingestion creation permits a body-only key.
    let key = if progressive_audio && !request.headers.contains_key("x-idempotency-key") {
        payload["clientRequestId"]
            .as_str()
            .filter(|value| !value.is_empty() && value.len() <= 128)
            .map(str::to_owned)
            .ok_or_else(|| validation_error("clientRequestId is required."))?
    } else {
        required_idempotency_key(request)?
    };
    if payload["clientRequestId"].as_str() != Some(key.as_str()) {
        return Err(api_error(
            409,
            "idempotency_conflict",
            "X-Idempotency-Key must match clientRequestId.",
        ));
    }
    Ok(key)
}

fn required_idempotency_key(request: &Request) -> Result<String, Response> {
    let key = request
        .headers
        .get("x-idempotency-key")
        .filter(|value| !value.is_empty() && value.len() <= 128)
        .cloned();
    key.ok_or_else(|| validation_error("X-Idempotency-Key must contain 1 to 128 characters."))
}

fn valid_requirement_id(value: &str) -> bool {
    known_requirement(value, "ready").is_some()
}

fn known_requirement(requirement_id: &str, status: &str) -> Option<Value> {
    Some(match requirement_id {
        "text-recognition" => requirement(
            "text-recognition",
            "Text recognition",
            &["pdf", "image"],
            status,
        ),
        "speech-recognition" => requirement(
            "speech-recognition",
            "Speech recognition",
            &["recording"],
            status,
        ),
        "speech-recognition-high-accuracy" => {
            // The runtime gives this row a detail only when an installed copy is not
            // used (cpu speech content); a fixture detail would claim exactly that.
            let mut value = requirement(
                "speech-recognition-high-accuracy",
                "High-accuracy speech recognition",
                &["recording"],
                status,
            );
            if let Some(fields) = value.as_object_mut() {
                fields.remove("detail");
            }
            value
        }
        "speaker-diarization" => requirement(
            "speaker-diarization",
            "Speaker diarization",
            &["recording"],
            status,
        ),
        "vertical-japanese-reader" => requirement(
            "vertical-japanese-reader",
            "Vertical Japanese reader",
            &["pdf", "image"],
            status,
        ),
        "structuring-runtime" => {
            requirement("structuring-runtime", "Ollama", &["structuring"], status)
        }
        "structuring-model" => requirement(
            "structuring-model",
            "Capture structuring model",
            &["structuring"],
            status,
        ),
        _ => return None,
    })
}

fn valid_model_option_id(value: &str) -> bool {
    matches!(value, "qwen3.5-0.8b-v1" | "qwen3.5-2b-v1" | "qwen3.5-4b-v1")
}

fn model_option(option_id: &str, display_name: &str, model_reference: &str, status: &str) -> Value {
    let base_id = option_id.strip_suffix("-v1").unwrap_or(option_id);
    json!({
        "optionId": option_id,
        "displayName": display_name,
        "modelReference": model_reference,
        "expectedDigest": null,
        "downloadBytes": null,
        "profileId": format!("{base_id}-structure-v1"),
        "profileSpecSha256": "b".repeat(64),
        "status": status,
    })
}

fn requirement(
    requirement_id: &str,
    display_name: &str,
    required_for: &[&str],
    status: &str,
) -> Value {
    json!({
        "requirementId": requirement_id,
        "kind": requirement_id,
        "displayName": display_name,
        "status": status,
        "requiredFor": required_for,
        "installStrategy": "deterministic-fixture",
        "detail": "Available in deterministic verification mode.",
    })
}

fn sniff_source(content: &[u8]) -> Option<(&'static str, &'static str)> {
    if content.starts_with(b"%PDF-") {
        Some(("pdf", "application/pdf"))
    } else if content.starts_with(b"\x89PNG\r\n\x1a\n") {
        Some(("image", "image/png"))
    } else if content.starts_with(b"\xff\xd8\xff") {
        Some(("image", "image/jpeg"))
    } else if content.len() >= 12 && &content[..4] == b"RIFF" && &content[8..12] == b"WEBP" {
        Some(("image", "image/webp"))
    } else if content.len() >= 12 && &content[..4] == b"RIFF" && &content[8..12] == b"WAVE" {
        Some(("recording", "audio/wav"))
    } else if content.starts_with(b"ID3")
        || content
            .get(..2)
            .is_some_and(|value| matches!(value, b"\xff\xfb" | b"\xff\xf3" | b"\xff\xf2"))
    {
        Some(("recording", "audio/mpeg"))
    } else if content.starts_with(b"fLaC") {
        Some(("recording", "audio/flac"))
    } else if content.starts_with(b"OggS") {
        Some(("recording", "audio/ogg"))
    } else if content.len() >= 12 && &content[4..8] == b"ftyp" {
        Some(("recording", "audio/mp4"))
    } else {
        None
    }
}

fn fixture_text(content: &[u8], kind: &str, sha256: &str) -> String {
    let marker = b"CAPTURE_TEXT:";
    if let Some(index) = find_bytes(content, marker) {
        let candidate = String::from_utf8_lossy(&content[index + marker.len()..])
            .trim_matches(|character| matches!(character, '\0' | '\r' | '\n' | ' '))
            .to_owned();
        if !candidate.is_empty() {
            return candidate;
        }
    }
    format!(
        "Deterministic {kind} capture {}",
        sha256.get(..12).unwrap_or(sha256)
    )
}

fn engine_digest(engine: &str, model: &str) -> String {
    format!(
        "sha256:{}",
        sha256_hex(format!("{engine}:{model}").as_bytes())
    )
}

fn sha256_hex(value: &[u8]) -> String {
    format!("{:x}", Sha256::digest(value))
}

fn required_env(name: &str) -> Result<String, String> {
    env::var(name)
        .ok()
        .map(|value| value.trim().to_owned())
        .filter(|value| !value.is_empty())
        .ok_or_else(|| format!("{name} is required."))
}
