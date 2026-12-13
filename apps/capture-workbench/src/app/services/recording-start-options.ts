// Turns the choices stored with a recording into the fields that start its capture.
import type { DesktopCaptureOptions } from '../contracts';

export interface RecordingStartOptions {
  readonly identifySpeakers: boolean;
  readonly spokenLanguage?: string;
  readonly expectedTerms?: readonly string[];
  readonly requireSpeechRecognitionGpu?: true;
}

/** A choice nobody made is left out, so the start asks for nothing new. */
export function recordingStartOptions(
  stored: DesktopCaptureOptions | null | undefined,
  speakersReady: boolean,
): RecordingStartOptions {
  return {
    identifySpeakers: speakersReady && stored?.identifySpeakers === true,
    ...(stored?.spokenLanguage ? { spokenLanguage: stored.spokenLanguage } : {}),
    ...(stored?.expectedTerms?.length ? { expectedTerms: stored.expectedTerms } : {}),
    ...(stored?.requireSpeechRecognitionGpu ? { requireSpeechRecognitionGpu: true } : {}),
  };
}
