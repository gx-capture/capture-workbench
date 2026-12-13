use serde::Deserialize;

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct RuntimeInstallationStartInput {
    pub client_request_id: String,
    pub requirement_id: String,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct StructuringModelInstallationStartInput {
    pub client_request_id: String,
    pub option_id: String,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct RuntimeCreateCaptureInput {
    pub document_id: String,
    pub client_request_id: String,
    #[serde(default)]
    pub pdf_page_numbers: Option<Vec<u32>>,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct RuntimeRecordingCaptureInput {
    pub document_id: String,
    pub client_request_id: String,
    pub structuring_mode: String,
    /// Ask the runtime to label who speaks each segment.
    #[serde(default)]
    pub identify_speakers: bool,
    /// Optional spoken language tag (`zh`, `en`, `ja`, etc.) for speech recognition.
    #[serde(default)]
    pub spoken_language: Option<String>,
    #[serde(default)]
    pub expected_terms: Option<Vec<String>>,
    #[serde(default)]
    pub require_speech_recognition_gpu: bool,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct RuntimeCaptureEventsInput {
    pub id: String,
    pub last_event_id: Option<u64>,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct RuntimeIdInput {
    pub id: String,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct RuntimeRequirementInput {
    pub requirement_id: String,
}

#[derive(Clone, Debug, Deserialize)]
#[serde(rename_all = "camelCase")]
pub(crate) struct RuntimeCancelUploadInput {
    pub client_request_id: String,
}
