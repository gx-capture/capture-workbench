import type { OpenStructuringSession } from '../contracts.js';
import { CaptureRuntimeProtocolError } from '../errors.js';

const OPEN_STRUCTURING_SESSION_FIELDS: ReadonlySet<string> = new Set([
  'protocolVersion',
  'targetLanguage',
  'profileId',
  'providerCapability',
  'schemaDialect',
]);
const PROVIDER_CAPABILITY_FIELDS: ReadonlySet<string> = new Set([
  'provider',
  'schemaDialect',
]);

/**
 * A variable can satisfy the request type and still carry fields the runtime
 * rejects, such as the retired `captureId`, `clientRequestId` and
 * `capability`: the route and the idempotency key now carry the first two.
 */
export function assertOpenStructuringSessionFields(request: OpenStructuringSession): void {
  const capability = (request as { providerCapability?: unknown }).providerCapability;
  const unknown = [
    ...Object.keys(request).filter((field) => !OPEN_STRUCTURING_SESSION_FIELDS.has(field)),
    ...(capability !== null && typeof capability === 'object'
      ? Object.keys(capability)
          .filter((field) => !PROVIDER_CAPABILITY_FIELDS.has(field))
          .map((field) => `providerCapability.${field}`)
      : []),
  ];
  if (unknown.length > 0) {
    throw new CaptureRuntimeProtocolError(
      `Structuring session request has fields outside the contract: ${unknown.join(', ')}.`,
    );
  }
}
