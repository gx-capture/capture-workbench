"""Temporary file names and the recording size limit the runtime and its workers share.

Not part of ``capture_runtime.constants``: the speech workers import this module, and that
package holds the API version and the requirement ids, which would change the workers.
"""

from __future__ import annotations

WORKER_SOURCE_TEMP_PREFIX = "capture-worker-source-"
SPEECH_TEMP_PREFIX = "capture-workbench-speech-"
PROGRESSIVE_WINDOW_TEMP_PREFIX = "capture-progressive-window-"
SPEECH_SESSION_TEMP_DIR_PREFIX = "capture-speech-session-"
WORKER_TEMP_PREFIXES = (
    WORKER_SOURCE_TEMP_PREFIX,
    SPEECH_TEMP_PREFIX,
    PROGRESSIVE_WINDOW_TEMP_PREFIX,
)

RECORDING_MAX_SOURCE_BYTES = 2 * 1024**3
