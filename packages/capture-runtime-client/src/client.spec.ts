import { describe, expect, it } from 'vitest';
import { readFileSync } from 'node:fs';
import { createHash } from 'node:crypto';
import { resolve } from 'node:path';
import { CaptureRuntimeClient } from './client';
import {
  CAPTURE_CONTRACT_SET_SHA256,
  CAPTURE_DOCUMENT_SCHEMA_SHA256,
  RUNTIME_VERSION,
  type CaptureDocument,
  type CaptureEvent,
  type CaptureOcrProjection,
  type CaptureOperation,
  type OcrUnwrittenLine,
  type RuntimeInstallKind,
  type RuntimeInstallation,
  type RuntimeRequirement,
  type RuntimeTransportRequest,
  type StructuringSession,
  type SubmitStructuringBatch,
} from './contracts';
import { decodeJson, type RuntimeResponseModel } from './codec';
import {
  CaptureAuthenticationError,
  CaptureRecoveryError,
  CaptureRemoteError,
  CaptureRuntimeCompatibilityError,
  CaptureRuntimeError,
  CaptureRuntimeProtocolError,
  CaptureTransportError,
} from './errors';
import { InMemoryRuntimeTransport, assertLoopbackBaseUrl } from './transport';
import * as publicSdk from './index';

const ready = {
  ready: true,
  service: 'capture-runtime',
  apiVersion: '2.0',
  runtimeVersion: RUNTIME_VERSION,
  captureDocumentSchemaVersion: '2',
  captureDocumentSchemaSha256: CAPTURE_DOCUMENT_SCHEMA_SHA256,
  ocrCompute: {
    apiVersion: '2.0',
    schemaVersion: '1',
    service: 'capture-runtime',
    runtimeVersion: RUNTIME_VERSION,
    contractSetVersion: '2',
    contractSetSha256: CAPTURE_CONTRACT_SET_SHA256,
    mode: 'gpu',
    adapterClass: 'dedicated',
    reasonCode: null,
    userNoticeRequired: false,
    noticeCode: null,
  },
  capabilities: {
    captureKinds: ['pdf'],
    structuringModes: ['host'],
    supportsCancellation: true,
    supportsRawDiagnostics: true,
    maxUploadBytes: 100,
    maxChunkBytes: 10,
    checkpointIntervalMs: 500,
    heartbeatIntervalMs: 1000,
    stallTimeoutMs: 5000,
    supportsProgressiveRecording: true,
  },
};

const canonicalBundleBytes = Uint8Array.from(
  readFileSync(
    resolve(
      process.cwd(),
      'packages/capture-runtime/src/capture_runtime/assets/contract-set.json',
    ),
  ),
);
const canonicalContractIndex = {
  runtimeVersion: RUNTIME_VERSION,
  contractSetVersion: '2',
  surfaces: [{ id: 'v2' }],
  sha256: CAPTURE_CONTRACT_SET_SHA256,
  href: `/meta/v2/contracts/sha256/${CAPTURE_CONTRACT_SET_SHA256}`,
};

const ocrEngine = {
  status: 'resolved',
  engine: 'text-recognition',
  model: 'pp-ocrv6-medium',
  modelDigest: `sha256:${'a'.repeat(64)}`,
  device: 'directml',
  profileId: 'ocr-pipeline-v1',
  profileSpecSha256: 'b'.repeat(64),
};

const ocrSource = {
  sha256: 'b'.repeat(64),
  fileName: 'scan.pdf',
  mediaType: 'application/pdf',
  bytes: 1024,
};

const completedOcr = {
  apiVersion: '2.0',
  schemaVersion: '3',
  captureId: 'cap',
  status: 'completed',
  source: ocrSource,
  processedPageCount: 1,
  runtimeVersion: RUNTIME_VERSION,
  contractSetSha256: CAPTURE_CONTRACT_SET_SHA256,
  pages: [
    {
      page: 1,
      status: 'recognized',
      raster: { width: 1200, height: 1600, scale: 2, coordinateSystem: 'pixel' },
      text: '第一頁 法律文件',
      boxes: [
        {
          polygon: [
            { x: 10.5, y: 20.25 },
            { x: 310.75, y: 12.5 },
            { x: 320, y: 80.5 },
            { x: 5, y: 90 },
          ],
          text: '蝚砌???瘜??辣',
          confidence: 0.98,
        },
      ],
      confidence: 0.98,
      provenance: ocrEngine,
      failure: null,
    },
  ],
  provenance: ocrEngine,
  warnings: [],
  failure: null,
  createdAt: '2026-01-01T00:00:00Z',
};

const failedOcr = {
  apiVersion: '2.0',
  schemaVersion: '3',
  captureId: 'cap',
  status: 'failed',
  pages: [],
  processedPageCount: 0,
  runtimeVersion: RUNTIME_VERSION,
  contractSetSha256: CAPTURE_CONTRACT_SET_SHA256,
  source: null,
  provenance: ocrEngine,
  warnings: [],
  failure: {
    code: 'ocr_unavailable',
    message: 'PaddleOCR is not available.',
    stage: 'ocr',
    retryable: true,
  },
  createdAt: '2026-01-01T00:00:00Z',
};

function sharedPerspectiveOcrFixture(): Record<string, unknown> {
  const fixture = JSON.parse(
    readFileSync(
      resolve(
        process.cwd(),
        'packages/capture-runtime/tests/fixtures/ocr-projection-v3-perspective.json',
      ),
      'utf8',
    ),
  ) as Record<string, unknown>;
  fixture['contractSetSha256'] = CAPTURE_CONTRACT_SET_SHA256;
  fixture['runtimeVersion'] = RUNTIME_VERSION;
  return fixture;
}

type SharedPageSelectionFixture = {
  readonly pdfPageNumbers: readonly number[];
  readonly projection: Record<string, unknown>;
  readonly invalidPdfPageNumbers: readonly (readonly number[])[];
  readonly invalidProjectionPageOrders: readonly (readonly number[])[];
};

function sharedPageSelectionFixture(): SharedPageSelectionFixture {
  const fixture = JSON.parse(
    readFileSync(
      resolve(
        process.cwd(),
        'packages/capture-runtime/tests/fixtures/ocr-page-selection-v3.json',
      ),
      'utf8',
    ),
  ) as SharedPageSelectionFixture;
  fixture.projection['contractSetSha256'] = CAPTURE_CONTRACT_SET_SHA256;
  fixture.projection['runtimeVersion'] = RUNTIME_VERSION;
  return fixture;
}

type ReferencedInvalidCorpusCase = {
  readonly name: string;
  readonly base: 'completed' | 'failed';
  readonly path: readonly string[];
  readonly operation: 'replace' | 'remove' | 'add';
  readonly value?: unknown;
};

function sharedReferencedInvalidCorpus(): readonly ReferencedInvalidCorpusCase[] {
  const fixture = JSON.parse(
    readFileSync(
      resolve(
        process.cwd(),
        'packages/capture-runtime/tests/fixtures/ocr-projection-v3-referenced-invalid-corpus.json',
      ),
      'utf8',
    ),
  ) as { readonly cases: readonly ReferencedInvalidCorpusCase[] };
  return fixture.cases;
}

function applyReferencedInvalidMutation(
  payload: Record<string, unknown>,
  invalid: ReferencedInvalidCorpusCase,
): void {
  let parent = payload;
  for (const segment of invalid.path.slice(0, -1)) {
    const value = parent[segment];
    if (!value || typeof value !== 'object' || Array.isArray(value)) {
      throw new Error(`Invalid corpus path is not an object: ${invalid.name}`);
    }
    parent = value as Record<string, unknown>;
  }
  const field = invalid.path[invalid.path.length - 1];
  if (!field) throw new Error(`Invalid corpus path is empty: ${invalid.name}`);
  if (invalid.operation === 'remove') delete parent[field];
  else parent[field] = invalid.value;
}

function withDiscovery(
  routes: ConstructorParameters<typeof InMemoryRuntimeTransport>[0],
  visited?: string[],
): ConstructorParameters<typeof InMemoryRuntimeTransport>[0] {
  const observe = (path: string) => visited?.push(path);
  return [
    {
      path: '/v2/health/ready',
      handle: () => {
        observe('/v2/health/ready');
        return Response.json(ready);
      },
    },
    {
      path: '/meta/v2/contracts',
      handle: () => {
        observe('/meta/v2/contracts');
        return Response.json(canonicalContractIndex);
      },
    },
    {
      path: canonicalContractIndex.href,
      handle: () => {
        observe(canonicalContractIndex.href);
        return new Response(canonicalBundleBytes, {
          headers: {
            'Content-Type': 'application/json',
            'X-Contract-SHA256': CAPTURE_CONTRACT_SET_SHA256,
            ETag: `"${CAPTURE_CONTRACT_SET_SHA256}"`,
          },
        });
      },
    },
    ...routes,
  ];
}

describe('CaptureRuntimeClient', () => {
  it('binds the public allowlist and package metadata to the runtime contract asset', () => {
    const assetRoot = resolve(
      process.cwd(),
      'packages/capture-runtime/src/capture_runtime/assets',
    );
    const bundle = readFileSync(resolve(assetRoot, 'contract-set.json'));
    const digest = readFileSync(
      resolve(assetRoot, 'contract-set.sha256'),
      'utf8',
    ).trim();
    const packageManifest = JSON.parse(
      readFileSync(
        resolve(process.cwd(), 'packages/capture-runtime-client/package.json'),
        'utf8',
      ),
    ) as { contractSetSha256?: string };
    expect(createHash('sha256').update(bundle).digest('hex')).toBe(digest);
    expect(CAPTURE_CONTRACT_SET_SHA256).toBe(digest);
    expect(packageManifest.contractSetSha256).toBe(digest);
  });
  it('bundles the speech_recognition_memory_exhausted failure code in the contract set', () => {
    const bundled = JSON.parse(
      readFileSync(
        resolve(
          process.cwd(),
          'packages/capture-runtime-client/src/private/assets/contract-set.json',
        ),
        'utf8',
      ),
    ) as { failureCodes?: Array<{ code: string; message: string }> };
    expect(bundled.failureCodes).toContainEqual({
      code: 'speech_recognition_memory_exhausted',
      message: 'Speech recognition ran out of memory.',
    });
  });
  it('requests only v2 runtime paths and hides generated codec exports', async () => {
    const requestedPaths: string[] = [];
    const innerTransport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          path: '/v2/runtime/requirements',
          handle: () => Response.json({ items: [] }),
        },
        {
          path: '/v2/runtime/installations',
          handle: () => Response.json({ items: [] }),
        },
        {
          path: '/v2/runtime/structuring-model-options',
          handle: () => Response.json({ catalogSha256: 'a'.repeat(64), items: [] }),
        },
      ]),
    );
    const client = new CaptureRuntimeClient({
      baseUrl: 43123,
      transport: {
        request: (request) => {
          requestedPaths.push(request.path);
          return innerTransport.request(request);
        },
      },
      maxRetries: 0,
    });

    await client.getRequirements();
    await client.listInstallations();
    await client.getModelOptions();
    await client.getReady();

    expect(requestedPaths.length).toBeGreaterThan(0);
    for (const path of requestedPaths) {
      expect(path).not.toContain(`/v${1}/`);
      expect(path).toMatch(/^\/(?:v2|meta\/v2)\//u);
    }
    const apiPaths = requestedPaths.filter((path) => !path.startsWith('/meta/'));
    expect(apiPaths.every((path) => path.startsWith('/v2/'))).toBe(true);
    expect(Object.keys(publicSdk)).not.toContain('decodeJson');
    expect(Object.keys(publicSdk)).not.toContain('CaptureJobV1');
    expect(Object.keys(publicSdk)).not.toContain('CaptureJobV2');
    expect(Object.keys(publicSdk)).not.toContain('CaptureFailureV1');
    expect(Object.keys(publicSdk)).not.toContain('CaptureFailure');
  });

  it('exports no type under a retired or moved name', () => {
    // Object.keys sees only values. Each entry fails the type check when the
    // package exports that type again. The suffixed schema name is guarded by
    // the retired-names gate, which rejects it anywhere in the source.
    type RetiredOrMovedTypes = [
      // @ts-expect-error -- retired: the async failure object is OperationFailure.
      import('./index').CaptureFailure,
      // @ts-expect-error -- moved: the Workbench UI package owns the review types.
      import('./index').CaptureReview,
      // @ts-expect-error -- moved: the Workbench UI package owns the review types.
      import('./index').CaptureReviewEdit,
    ];
    const retired: RetiredOrMovedTypes | undefined = undefined;
    expect(retired).toBeUndefined();
  });

  it('publishes the canonical value-level OCR projection parser', () => {
    expect(publicSdk.parseCaptureOcrProjection(completedOcr)).toBe(completedOcr);
    expect(() => publicSdk.parseCaptureOcrProjection({
      captureId: 'cap',
      status: 'completed',
    })).toThrow(CaptureRuntimeProtocolError);
  });

  it('accepts OCR projections for the same runtime minor and rejects other minors or invalid versions', () => {
    const [majorText, minorText, patchText] = RUNTIME_VERSION.split('.', 3);
    const sameMinorNextPatch = `${majorText}.${minorText}.${Number.parseInt(patchText, 10) + 1}`;
    const nextMinor = `${majorText}.${Number.parseInt(minorText, 10) + 1}.0`;
    const nextMajor = `${Number.parseInt(majorText, 10) + 1}.${minorText}.0`;
    expect(
      publicSdk.parseCaptureOcrProjection({
        ...completedOcr,
        runtimeVersion: sameMinorNextPatch,
      }).runtimeVersion,
    ).toBe(sameMinorNextPatch);
    for (const rejectedVersion of [
      nextMinor,
      nextMajor,
      `${sameMinorNextPatch}-rc.1`,
      `${sameMinorNextPatch}+build.2`,
      'not-a-version',
      '1.2',
    ]) {
      expect(() =>
        publicSdk.parseCaptureOcrProjection({
          ...completedOcr,
          runtimeVersion: rejectedVersion,
        }),
      ).toThrow(CaptureRuntimeProtocolError);
    }
  });

  it('discovers and negotiates versions plus schema hash', async () => {
    const operation = (
      path: string,
      overrides: Record<string, unknown> = {},
    ) => ({
      path,
      method: path.includes('/v2/') ? 'GET' : 'GET',
      surface: 'v2',
      body: { kind: 'none' },
      requiredHeaders: [],
      idempotency: { mode: 'none', header: null },
      responseStatusCodes: [200],
      ...overrides,
    });
    const bundle = {
      contractSetVersion: '2',
      schemaDialect: 'https://json-schema.org/draft/2020-12/schema',
      surfaces: [{ id: 'v2' }],
      schemas: [
        {
          name: 'CaptureDocument',
          schemaSha256: CAPTURE_DOCUMENT_SCHEMA_SHA256,
        },
      ],
      operations: [
        operation('/v2/health/ready'),
        operation('/v2/captures', {
          method: 'POST',
          body: { kind: 'json' },
          requiredHeaders: ['X-Idempotency-Key'],
          idempotency: { mode: 'required', header: 'X-Idempotency-Key' },
        }),
        operation('/v2/runtime/requirements'),
        operation('/v2/runtime/installations', {
          method: 'POST',
          requiredHeaders: ['X-Idempotency-Key'],
          idempotency: { mode: 'required', header: 'X-Idempotency-Key' },
        }),
        operation('/v2/runtime/structuring-model-options'),
        operation('/v2/runtime/structuring-model-installations', {
          method: 'POST',
          requiredHeaders: ['X-Idempotency-Key'],
          idempotency: { mode: 'required', header: 'X-Idempotency-Key' },
        }),
        operation('/v2/ingestions/{ingestion_id}/chunks/{chunk_index}', {
          method: 'PUT',
          body: { kind: 'binary' },
          requiredHeaders: ['Content-Range', 'Digest', 'X-Idempotency-Key'],
          idempotency: { mode: 'required', header: 'X-Idempotency-Key' },
        }),
        operation('/v2/captures/{capture_id}/events', {
          mediaType: 'text/event-stream',
          optionalHeaders: ['Last-Event-ID'],
          streaming: { kind: 'sse', lastEventIdHeader: 'Last-Event-ID' },
        }),
        operation('/v2/captures/{capture_id}/raw'),
        operation('/v2/captures/{capture_id}/ocr', {
          responseSchema: 'CaptureOcrProjection',
        }),
        operation('/v2/captures/{capture_id}/result'),
        operation('/v2/captures/{capture_id}/structure/session', {
          method: 'POST',
          body: { kind: 'json' },
          requiredHeaders: ['X-Idempotency-Key'],
          idempotency: { mode: 'required', header: 'X-Idempotency-Key' },
        }),
        operation('/v2/captures/{capture_id}/structure/session/batches/{batch_index}', {
          method: 'GET',
        }),
        operation('/v2/captures/{capture_id}/structure/session/batches/{batch_index}', {
          method: 'PUT',
          body: { kind: 'json' },
          requiredHeaders: ['X-Idempotency-Key'],
          idempotency: { mode: 'required', header: 'X-Idempotency-Key' },
        }),
      ],
      problems: [],
      failureCodes: [],
      invariants: [],
    };
    const bytes = new TextEncoder().encode(JSON.stringify(bundle));
    const digestBuffer = await crypto.subtle.digest('SHA-256', bytes);
    const digest = Array.from(new Uint8Array(digestBuffer), (byte) =>
      byte.toString(16).padStart(2, '0'),
    ).join('');
    const index = {
      runtimeVersion: RUNTIME_VERSION,
      contractSetVersion: '2',
      surfaces: [{ id: 'v2' }],
      sha256: digest,
      href: `/meta/v2/contracts/sha256/${digest}`,
    };
    const transport = new InMemoryRuntimeTransport([
      { path: '/v2/health/ready', handle: () => Response.json(ready) },
      { path: '/meta/v2/contracts', handle: () => Response.json(index) },
      {
        path: index.href,
        handle: () =>
          new Response(bytes, {
            headers: {
              'Content-Type': 'application/json',
              'X-Contract-SHA256': digest,
              ETag: `"${digest}"`,
            },
          }),
      },
    ]);
    const discovery = await new CaptureRuntimeClient({
      baseUrl: 43123,
      transport,
      expectedContractSetSha256: digest,
    }).discover();
    expect(discovery.captureDocumentSchemaSha256).toBe(CAPTURE_DOCUMENT_SCHEMA_SHA256);
  });

  it('fails closed on an incompatible schema hash', async () => {
    const transport = new InMemoryRuntimeTransport([
      {
        path: '/v2/health/ready',
        handle: () =>
          Response.json({ ...ready, captureDocumentSchemaSha256: 'wrong' }),
      },
    ]);
    await expect(
      new CaptureRuntimeClient({
        baseUrl: 43123,
        transport,
        expectedContractSetSha256: '0'.repeat(64),
      }).discover(),
    ).rejects.toBeInstanceOf(CaptureRuntimeCompatibilityError);
  });

  it('checks runtimeVersion major/minor during handshake', async () => {
    const [majorText, minorText, patchText] = RUNTIME_VERSION.split('.', 3);
    const sameMinorNextPatch = `${majorText}.${minorText}.${Number.parseInt(patchText, 10) + 1}`;
    const nextMinor = `${majorText}.${Number.parseInt(minorText, 10) + 1}.0`;
    const nextMajor = `${Number.parseInt(majorText, 10) + 1}.${minorText}.0`;

    const acceptedTransport = new InMemoryRuntimeTransport([
      {
        path: '/v2/health/ready',
        handle: () =>
          Response.json({ ...ready, runtimeVersion: sameMinorNextPatch }),
      },
      {
        path: '/meta/v2/contracts',
        handle: () => Response.json(canonicalContractIndex),
      },
      {
        path: canonicalContractIndex.href,
        handle: () =>
          new Response(canonicalBundleBytes, {
            headers: {
              'Content-Type': 'application/json',
              'X-Contract-SHA256': CAPTURE_CONTRACT_SET_SHA256,
              ETag: `"${CAPTURE_CONTRACT_SET_SHA256}"`,
            },
          }),
      },
    ]);
    const discovery = await new CaptureRuntimeClient({
      baseUrl: 43123,
      transport: acceptedTransport,
    }).discover();
    expect(discovery.ready.runtimeVersion).toBe(sameMinorNextPatch);

    for (const rejectedVersion of [
      nextMinor,
      nextMajor,
      `${sameMinorNextPatch}-rc.1`,
      `${sameMinorNextPatch}+build.2`,
      'not-a-version',
      '1.2',
    ]) {
      const rejectedTransport = new InMemoryRuntimeTransport([
        {
          path: '/v2/health/ready',
          handle: () =>
            Response.json({ ...ready, runtimeVersion: rejectedVersion }),
        },
      ]);
      await expect(
        new CaptureRuntimeClient({
          baseUrl: 43123,
          transport: rejectedTransport,
        }).discover(),
      ).rejects.toThrow(
        new CaptureRuntimeCompatibilityError(
          `runtime version ${rejectedVersion} is incompatible with client runtime version ${RUNTIME_VERSION}`,
        ),
      );
    }
  });

  it('negotiates the contract before direct operations and caches the result', async () => {
    const visited: string[] = [];
    const transport = new InMemoryRuntimeTransport(
      withDiscovery(
        [
          {
            path: '/v2/runtime/requirements',
            handle: () => {
              visited.push('/v2/runtime/requirements');
              return Response.json({ items: [] });
            },
          },
        ],
        visited,
      ),
    );
    const client = new CaptureRuntimeClient({ baseUrl: 43123, transport });

    await client.getRequirements();
    await client.getRequirements();

    expect(visited).toEqual([
      '/v2/health/ready',
      '/meta/v2/contracts',
      canonicalContractIndex.href,
      '/v2/runtime/requirements',
      '/v2/runtime/requirements',
    ]);
  });

  it('gets completed and failed OCR projections through the discovered operation', async () => {
    const visited: string[] = [];
    const transport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          path: '/v2/captures/cap/ocr',
          handle: () => {
            visited.push('/v2/captures/cap/ocr');
            return Response.json(completedOcr);
          },
        },
      ], visited),
    );
    const client = new CaptureRuntimeClient({ baseUrl: 43123, transport });

    const completed = await client.getOcr('cap');
    expect(completed.pages).toHaveLength(1);
    const pageProvenance = completed.pages[0]?.provenance;
    expect(
      pageProvenance !== undefined && pageProvenance.status === 'resolved'
        ? pageProvenance.engine
        : undefined,
    ).toBe('text-recognition');
    expect(completed.pages[0]?.boxes?.[0]?.polygon).toEqual([
      { x: 10.5, y: 20.25 },
      { x: 310.75, y: 12.5 },
      { x: 320, y: 80.5 },
      { x: 5, y: 90 },
    ]);
    expect(visited[visited.length - 1]).toBe('/v2/captures/cap/ocr');

    const failedTransport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          path: '/v2/captures/cap/ocr',
          handle: () => Response.json(failedOcr),
        },
      ]),
    );
    const failed = await new CaptureRuntimeClient({
      baseUrl: 43123,
      transport: failedTransport,
    }).getOcr('cap');
    expect(failed.status).toBe('failed');
    expect(failed.failure?.code).toBe('ocr_unavailable');
  });

  it.each([
    [401, 'unauthorized', CaptureAuthenticationError],
    [403, 'origin_not_allowed', CaptureRemoteError],
    [403, 'forbidden_by_proxy', CaptureRemoteError],
    // The status decides: a 403 naming `unauthorized` is still a refusal.
    [403, 'unauthorized', CaptureRemoteError],
    [404, 'capture_not_found', CaptureRuntimeError],
    [409, 'ocr_unavailable', CaptureRuntimeError],
  ] as const)('maps OCR HTTP %s %s to the stable error taxonomy', async (status, code, errorType) => {
    const transport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          path: '/v2/captures/cap/ocr',
          handle: () =>
            new Response(
              JSON.stringify({
                error: {
                  code,
                  message: code === 'ocr_unavailable' ? 'OCR is pending.' : 'OCR request failed.',
                  details: {
                    retryable: status === 409,
                    ...(status === 403 ? { category: 'authentication' } : {}),
                  },
                },
              }),
              { status, headers: { 'Content-Type': 'application/json' } },
            ),
        },
      ]),
    );
    await expect(
      new CaptureRuntimeClient({ baseUrl: 43123, transport }).getOcr('cap'),
    ).rejects.toMatchObject({ status, code });
    await expect(
      new CaptureRuntimeClient({ baseUrl: 43123, transport }).getOcr('cap'),
    ).rejects.toBeInstanceOf(errorType);
    if (status === 403) {
      // A refused origin is an authorization error, never a bad token.
      const refused = await new CaptureRuntimeClient({ baseUrl: 43123, transport })
        .getOcr('cap')
        .catch((error: unknown) => error);
      expect(refused).not.toBeInstanceOf(CaptureAuthenticationError);
      expect(refused).toMatchObject({ category: 'authorization' });
    }
  });

  it('reads download bytes on an installation and rejects an inconsistent pair', async () => {
    const installation = {
      installationId: 'install-1',
      requirementId: 'speech-recognition',
      status: 'running',
      progress: 0.4,
      createdAt: '2026-11-02T00:00:00Z',
      updatedAt: '2026-11-02T00:00:00Z',
    };
    const decode = (body: object) =>
      decodeJson<RuntimeInstallation>(
        new Response(JSON.stringify(body)),
        undefined,
        'RuntimeInstallation',
      );

    const downloading = await decode({
      ...installation,
      downloadBytes: 1000,
      downloadedBytes: 400,
    });
    expect([downloading.downloadedBytes, downloading.downloadBytes]).toEqual([400, 1000]);
    expect((await decode(installation)).downloadBytes).toBeUndefined();

    for (const download of [
      { downloadBytes: 1000 },
      { downloadedBytes: 400 },
      { downloadBytes: 1000, downloadedBytes: 1001 },
      { downloadBytes: 0, downloadedBytes: 0 },
      { downloadBytes: 1000, downloadedBytes: 1.5 },
    ]) {
      await expect(decode({ ...installation, ...download })).rejects.toBeInstanceOf(
        CaptureRuntimeProtocolError,
      );
    }
  });

  it('decodes installKind on requirements and installations and rejects invalid values', async () => {
    const requirement = {
      requirementId: 'speech-recognition',
      kind: 'speech-recognition',
      displayName: 'Speech recognition',
      status: 'installable',
      requiredFor: ['recording'],
      installStrategy: 'runtime-catalog',
    };
    const installation = {
      installationId: 'install-1',
      requirementId: 'speech-recognition',
      status: 'running',
      progress: 0.4,
      createdAt: '2026-11-02T00:00:00Z',
      updatedAt: '2026-11-02T00:00:00Z',
    };
    const decodeRequirement = (body: object) =>
      decodeJson<RuntimeRequirement>(
        new Response(JSON.stringify(body)),
        undefined,
        'RuntimeRequirement',
      );
    const decodeInstallation = (body: object) =>
      decodeJson<RuntimeInstallation>(
        new Response(JSON.stringify(body)),
        undefined,
        'RuntimeInstallation',
      );

    expect((await decodeRequirement(requirement)).installKind).toBeUndefined();
    expect((await decodeRequirement({ ...requirement, installKind: null })).installKind).toBeNull();
    expect((await decodeInstallation(installation)).installKind).toBeUndefined();
    expect((await decodeInstallation({ ...installation, installKind: null })).installKind).toBeNull();

    const kinds: readonly RuntimeInstallKind[] = ['install', 'update', 'reuse'];
    for (const installKind of kinds) {
      expect((await decodeRequirement({ ...requirement, installKind })).installKind).toBe(installKind);
      expect((await decodeInstallation({ ...installation, installKind })).installKind).toBe(installKind);
    }

    await expect(
      decodeRequirement({ ...requirement, installKind: 'reinstall' }),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    await expect(
      decodeInstallation({ ...installation, installKind: 'reinstall' }),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    await expect(
      decodeRequirement({ ...requirement, status: 'ready', installKind: 'reuse' }),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    await expect(
      decodeRequirement({ ...requirement, installKind: 'reuse', downloadBytes: 1000 }),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    await expect(
      decodeInstallation({ ...installation, installKind: 'reuse', downloadBytes: 1000, downloadedBytes: 0 }),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    expect(
      (await decodeInstallation({ ...installation, installKind: 'update', downloadBytes: 1000, downloadedBytes: 0 }))
        .downloadBytes,
    ).toBe(1000);
  });

  it('decodes speech-recognition-high-accuracy requirements and installations and starts installation', async () => {
    const reuseRequirement = {
      requirementId: 'speech-recognition-high-accuracy',
      kind: 'speech-recognition-high-accuracy',
      displayName: 'High-accuracy speech recognition',
      status: 'installable',
      optional: true,
      requiredFor: ['recording'],
      installStrategy: 'runtime-catalog',
      installKind: 'reuse',
      artifact: null,
      detail: 'The installed files are checked again for this release.',
    };
    const unavailableRequirement = {
      requirementId: 'speech-recognition-high-accuracy',
      kind: 'speech-recognition-high-accuracy',
      displayName: 'High-accuracy speech recognition',
      status: 'unavailable',
      optional: true,
      requiredFor: ['recording'],
      installStrategy: 'runtime-catalog',
      artifact: null,
      detail: 'The high-accuracy speech model runs only with the cuda speech recognition content; this computer uses the cpu content.',
    };
    const reuseInstallation = {
      installationId: 'install-ha-1',
      requirementId: 'speech-recognition-high-accuracy',
      status: 'running',
      progress: 0.5,
      installKind: 'reuse',
      createdAt: '2026-12-20T00:00:00Z',
      updatedAt: '2026-12-20T00:00:00Z',
    };

    const decodedReuse = await decodeJson<RuntimeRequirement>(
      new Response(JSON.stringify(reuseRequirement)),
      undefined,
      'RuntimeRequirement',
    );
    expect(decodedReuse.requirementId).toBe('speech-recognition-high-accuracy');
    expect(decodedReuse.installKind).toBe('reuse');
    expect(decodedReuse.downloadBytes).toBeUndefined();

    const decodedUnavailable = await decodeJson<RuntimeRequirement>(
      new Response(JSON.stringify(unavailableRequirement)),
      undefined,
      'RuntimeRequirement',
    );
    expect(decodedUnavailable.status).toBe('unavailable');
    expect(decodedUnavailable.installKind).toBeUndefined();

    const decodedInstallation = await decodeJson<RuntimeInstallation>(
      new Response(JSON.stringify(reuseInstallation)),
      undefined,
      'RuntimeInstallation',
    );
    expect(decodedInstallation.requirementId).toBe('speech-recognition-high-accuracy');
    expect(decodedInstallation.installKind).toBe('reuse');

    let receivedBody: string | undefined;
    const client = new CaptureRuntimeClient({
      baseUrl: 43123,
      transport: new InMemoryRuntimeTransport(
        withDiscovery([
          {
            method: 'POST',
            path: '/v2/runtime/installations',
            handle: (request) => {
              receivedBody = typeof request.body === 'string' ? request.body : undefined;
              return Response.json(reuseInstallation);
            },
          },
        ]),
      ),
    });
    const started = await client.startInstallation(
      'speech-recognition-high-accuracy',
      'idempotency-ha-1',
    );
    expect(started.requirementId).toBe('speech-recognition-high-accuracy');
    expect(JSON.parse(receivedBody ?? '{}')).toEqual({
      requirementId: 'speech-recognition-high-accuracy',
      consent: true,
    });
  });

  it('reads page and media progress on an operation and rejects what does not fit its kind', async () => {
    const operation = {
      protocolVersion: '2',
      captureId: 'cap',
      ingestionId: 'ing',
      status: 'extracting',
      partialRevision: 0,
      lastEventSequence: 4,
      createdAt: '2026-11-03T00:00:00Z',
      updatedAt: '2026-11-03T00:00:00Z',
    };
    const decode = (body: object) =>
      decodeJson<CaptureOperation>(
        new Response(JSON.stringify(body)),
        undefined,
        'CaptureOperation',
      );

    const pdf = await decode({ ...operation, kind: 'pdf', pagesDone: 9, pagesTotal: 12 });
    expect([pdf.pagesDone, pdf.pagesTotal]).toEqual([9, 12]);
    const audio = await decode({
      ...operation,
      kind: 'recording',
      durationMs: 2_490_000,
      coveredUntilMs: 724_000,
      pagesDone: null,
      pagesTotal: null,
    });
    expect([audio.coveredUntilMs, audio.durationMs]).toEqual([724_000, 2_490_000]);
    expect((await decode({ ...operation, kind: 'image' })).pagesTotal).toBeUndefined();

    for (const progress of [
      { kind: 'pdf', pagesDone: 3 },
      { kind: 'pdf', pagesTotal: 3 },
      { kind: 'pdf', pagesDone: 4, pagesTotal: 3 },
      { kind: 'pdf', pagesDone: 0, pagesTotal: 0 },
      { kind: 'image', pagesDone: 0.5, pagesTotal: 1 },
      { kind: 'recording', pagesDone: 1, pagesTotal: 2 },
      { pagesDone: 1, pagesTotal: 2 },
      { kind: 'pdf', durationMs: 1000 },
      { kind: 'image', coveredUntilMs: 1000 },
      { kind: 'recording', durationMs: -1 },
    ]) {
      await expect(decode({ ...operation, ...progress })).rejects.toBeInstanceOf(
        CaptureRuntimeProtocolError,
      );
    }
  });

  it('checks page and media progress on SSE capture events', async () => {
    const stream = (events: object[]) =>
      new InMemoryRuntimeTransport(
        withDiscovery([
          {
            path: '/v2/captures/cap/events',
            handle: () =>
              new Response(
                events
                  .map((event, index) => `id: ${index + 1}
data: ${JSON.stringify(event)}

`)
                  .join(''),
                { headers: { 'Content-Type': 'text/event-stream' } },
              ),
          },
        ]),
      );
    const read = async (events: object[]) => {
      const seen: CaptureEvent[] = [];
      for await (const event of new CaptureRuntimeClient({
        baseUrl: 43123,
        transport: stream(events),
      }).captureEvents('cap', { maxReconnects: 0 }))
        seen.push(event);
      return seen;
    };
    const event = { captureId: 'cap', kind: 'pdf', eventType: 'checkpoint', stage: 'extracting' };

    const seen = await read([
      { ...event, sequence: 1, pagesDone: 0, pagesTotal: 12 },
      { ...event, sequence: 2, pagesDone: 1, pagesTotal: 12 },
      { ...event, sequence: 3, eventType: 'completed' },
    ]);
    expect(seen.map((item) => item.pagesDone ?? null)).toEqual([0, 1, null]);
    const audio = await read([
      { ...event, kind: 'recording', sequence: 1, coveredUntilMs: 60_000, durationMs: 120_000 },
      { ...event, kind: 'recording', sequence: 2, eventType: 'completed' },
    ]);
    expect(audio[0]?.durationMs).toBe(120_000);
    await expect(
      read([{ ...event, sequence: 1, pagesDone: 13, pagesTotal: 12 }]),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    await expect(
      read([{ ...event, sequence: 1, durationMs: 1000 }]),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
  });

  it('rejects OCR projections with invalid page, box, provenance, and terminal invariants', async () => {
    const invalid = structuredClone(completedOcr);
    invalid.pages[0].boxes[0].polygon[0].x = invalid.pages[0].raster.width + 1;
    await expect(
      decodeJson(
        new Response(JSON.stringify(invalid)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const rectangleOnly = structuredClone(completedOcr) as Record<string, unknown>;
    const rectanglePage = (rectangleOnly['pages'] as Record<string, unknown>[])[0];
    rectanglePage['boxes'] = [{ x: 10, y: 20, width: 300, height: 60 }];
    await expect(
      decodeJson(
        new Response(JSON.stringify(rectangleOnly)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const tooFewPoints = structuredClone(completedOcr);
    tooFewPoints.pages[0].boxes[0].polygon = tooFewPoints.pages[0].boxes[0].polygon.slice(0, 3);
    await expect(
      decodeJson(
        new Response(JSON.stringify(tooFewPoints)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    // A box is a region where text was recognized, so it never has empty text.
    const emptyBoxText = structuredClone(completedOcr);
    emptyBoxText.pages[0].boxes[0].text = ' ';
    await expect(
      decodeJson(
        new Response(JSON.stringify(emptyBoxText)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const negativePoint = structuredClone(completedOcr);
    negativePoint.pages[0].boxes[0].polygon[0].y = -0.01;
    await expect(
      decodeJson(
        new Response(JSON.stringify(negativePoint)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const nonFinitePoint = structuredClone(completedOcr);
    nonFinitePoint.pages[0].boxes[0].polygon[0].x = Number.POSITIVE_INFINITY;
    await expect(
      decodeJson(
        new Response(JSON.stringify(nonFinitePoint)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const unresolvedModelDigest = structuredClone(completedOcr);
    unresolvedModelDigest.provenance.modelDigest = `sha256:${'0'.repeat(64)}`;
    unresolvedModelDigest.pages[0].provenance.modelDigest =
      unresolvedModelDigest.provenance.modelDigest;
    await expect(
      decodeJson(
        new Response(JSON.stringify(unresolvedModelDigest)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const missingPages = { ...completedOcr } as Record<string, unknown>;
    delete missingPages.pages;
    await expect(
      decodeJson(
        new Response(JSON.stringify(missingPages)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const completedWithFailure = {
      ...completedOcr,
      failure: failedOcr.failure,
    };
    await expect(
      decodeJson(
        new Response(JSON.stringify(completedWithFailure)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const unavailableProvenance = {
      status: 'unavailable',
      profileId: 'ocr-pipeline-v1',
      profileSpecSha256: 'b'.repeat(64),
      reason: 'model_unavailable',
    };
    const failedWithUnavailableProvenance = {
      ...failedOcr,
      processedPageCount: 1,
      pages: [
        {
          page: 1,
          status: 'failed',
          raster: { width: 1200, height: 1600, scale: 2, coordinateSystem: 'pixel' },
          text: '',
          boxes: [],
          confidence: null,
          provenance: unavailableProvenance,
          failure: failedOcr.failure,
        },
      ],
      provenance: unavailableProvenance,
    };
    await expect(
      decodeJson(
        new Response(JSON.stringify(failedWithUnavailableProvenance)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).resolves.toMatchObject({ status: 'failed' });

    const recognizedWithUnavailableProvenance = {
      ...failedWithUnavailableProvenance,
      pages: [
        {
          ...failedWithUnavailableProvenance.pages[0],
          status: 'recognized',
          text: 'recognized',
          boxes: [
            {
              polygon: [
                { x: 1, y: 1 },
                { x: 11, y: 1 },
                { x: 11, y: 11 },
                { x: 1, y: 11 },
              ],
              text: 'recognized',
              confidence: 0.9,
            },
          ],
          confidence: 0.9,
          failure: null,
        },
      ],
    };
    await expect(
      decodeJson(
        new Response(JSON.stringify(recognizedWithUnavailableProvenance)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const completedWithUnavailableProvenance = {
      ...completedOcr,
      provenance: unavailableProvenance,
      pages: [{ ...completedOcr.pages[0], provenance: unavailableProvenance }],
    };
    await expect(
      decodeJson(
        new Response(JSON.stringify(completedWithUnavailableProvenance)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const completedWithoutPageProvenance = structuredClone(completedOcr);
    delete completedWithoutPageProvenance.pages[0].provenance;
    await expect(
      decodeJson(
        new Response(JSON.stringify(completedWithoutPageProvenance)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const completedWithoutRecognizedText = structuredClone(completedOcr);
    completedWithoutRecognizedText.pages[0].status = 'empty';
    completedWithoutRecognizedText.pages[0].text = '';
    completedWithoutRecognizedText.pages[0].boxes = [];
    completedWithoutRecognizedText.pages[0].confidence = null;
    completedWithoutRecognizedText.pages[0].provenance = null;
    await expect(
      decodeJson(
        new Response(JSON.stringify(completedWithoutRecognizedText)),
        undefined,
        'CaptureOcrProjection',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
  });

  it('accepts completed OCR with only empty pages', async () => {
    const empty = structuredClone(completedOcr);
    for (const page of empty.pages) {
      page.status = 'empty';
      page.text = '';
      page.boxes = [];
      page.confidence = null;
    }
    await expect(
      decodeJson(new Response(JSON.stringify(empty)), undefined, 'CaptureOcrProjection'),
    ).resolves.toEqual(empty);
  });

  it('shares the canonical perspective corpus with the Python validators', async () => {
    const perspective = sharedPerspectiveOcrFixture();
    const decoded = await decodeJson<Record<string, unknown>>(
      new Response(JSON.stringify(perspective)),
      undefined,
      'CaptureOcrProjection',
    );
    const pages = decoded['pages'] as Record<string, unknown>[];
    const boxes = pages[0]?.['boxes'] as Record<string, unknown>[];
    expect((boxes[0]?.['polygon'] as Record<string, unknown>[])[2]).toEqual({
      x: 104,
      y: 61.25,
    });

    const rectangle = structuredClone(perspective);
    const rectanglePage = (rectangle['pages'] as Record<string, unknown>[])[0]!;
    rectanglePage['boxes'] = [{ x: 4, y: 18, width: 100, height: 46 }];
    await expect(
      decodeJson(new Response(JSON.stringify(rectangle)), undefined, 'CaptureOcrProjection'),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const nonFinite = structuredClone(perspective);
    const nonFinitePage = (nonFinite['pages'] as Record<string, unknown>[])[0]!;
    const nonFiniteBox = (nonFinitePage['boxes'] as Record<string, unknown>[])[0]!;
    ((nonFiniteBox['polygon'] as Record<string, unknown>[])[0]!)['x'] = Number.NaN;
    await expect(
      decodeJson(new Response(JSON.stringify(nonFinite)), undefined, 'CaptureOcrProjection'),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    const outOfBounds = structuredClone(perspective);
    const outOfBoundsPage = (outOfBounds['pages'] as Record<string, unknown>[])[0]!;
    const outOfBoundsBox = (outOfBoundsPage['boxes'] as Record<string, unknown>[])[0]!;
    ((outOfBoundsBox['polygon'] as Record<string, unknown>[])[0]!)['x'] = 121;
    await expect(
      decodeJson(new Response(JSON.stringify(outOfBounds)), undefined, 'CaptureOcrProjection'),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
  });

  describe('unwritten lines, in the corpus shared with the Python validators', () => {
    const corpus = JSON.parse(
      readFileSync(
        resolve(process.cwd(), 'packages/capture-runtime/tests/fixtures/ocr-unwritten-lines.json'),
        'utf8',
      ),
    ) as {
      readonly boxText: string;
      readonly unwrittenLines: readonly OcrUnwrittenLine[];
      readonly invalid: readonly { readonly name: string; readonly unwrittenLines: unknown }[];
    };
    const decoded = (
      unwrittenLines: unknown,
      page: Record<string, unknown> = {},
    ): Promise<CaptureOcrProjection> => {
      const projection = sharedPerspectiveOcrFixture();
      const first = (projection['pages'] as Record<string, unknown>[])[0]!;
      (first['boxes'] as Record<string, unknown>[])[0]!['text'] = corpus.boxText;
      Object.assign(first, page, { unwrittenLines });
      return decodeJson(new Response(JSON.stringify(projection)), undefined, 'CaptureOcrProjection');
    };

    it('accepts ends on the page and places in the text, counted in code points', async () => {
      const { pages } = await decoded(corpus.unwrittenLines);
      expect(pages[0]?.unwrittenLines).toEqual(corpus.unwrittenLines);
    });

    it.each(corpus.invalid)('rejects: $name', async ({ unwrittenLines }) => {
      await expect(decoded(unwrittenLines)).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    });

    it('rejects more lines than the contract takes, and lines of a page without text', async () => {
      const line = corpus.unwrittenLines[2];
      const many = Array.from({ length: 10_001 }, () => line);
      await expect(decoded(many)).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
      const empty = { status: 'empty', text: '', boxes: [], confidence: null };
      await expect(decoded([], empty)).resolves.toMatchObject({ status: 'completed' });
      await expect(decoded([line], empty)).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    });

    it('accepts a page without the field, as earlier runtimes wrote it', async () => {
      const { pages } = await decoded(undefined);
      expect(pages[0]).not.toHaveProperty('unwrittenLines');
    });
  });

  it('shares referenced DTO invalid corpus rejections with the Python validators', async () => {
    const corpus = sharedReferencedInvalidCorpus();
    expect(corpus).toHaveLength(12);
    for (const invalid of corpus) {
      const payload = structuredClone(
        invalid.base === 'completed' ? completedOcr : failedOcr,
      ) as Record<string, unknown>;
      applyReferencedInvalidMutation(payload, invalid);
      await expect(
        decodeJson(
          new Response(JSON.stringify(payload)),
          undefined,
          'CaptureOcrProjection',
        ),
      ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    }
  });

  it('redacts credentials from common errors', () => {
    const error = new CaptureRuntimeError(
      401,
      'unauthorized',
      'Bearer very-secret-token',
    );
    expect(error.message).not.toContain('very-secret-token');
    expect(assertLoopbackBaseUrl(43123)).toBe('http://127.0.0.1:43123');
    expect(() => assertLoopbackBaseUrl('http://localhost:43123')).toThrow();
  });

  it('maps remote diagnostics and malformed responses to stable errors', async () => {
    const remote = new Response(
      JSON.stringify({
        error: {
          code: 'new_problem',
          message: 'conflict',
          details: {
            category: 'conflict',
            retryable: true,
            issues: [{ message: 'duplicate' }],
            requestId: 'body-id',
          },
        },
      }),
      {
        status: 409,
        headers: {
          'Content-Type': 'application/json',
          'X-Request-ID': 'header-id',
        },
      },
    );
    await expect(decodeJson(remote)).rejects.toMatchObject({
      code: 'new_problem',
      category: 'conflict',
      retryable: true,
      requestId: 'header-id',
    });
    await expect(
      decodeJson(
        new Response(
          JSON.stringify({
            error: { code: 'unauthorized', message: 'Bearer secret' },
          }),
          { status: 401 },
        ),
      ),
    ).rejects.toBeInstanceOf(CaptureAuthenticationError);
    await expect(
      decodeJson(new Response('not-json', { status: 200 })),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
  });

  it('resumes SSE events and sends idempotency keys', async () => {
    let received: RequestInit | undefined;
    const transport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          path: '/v2/captures/cap/events',
          handle: (request) => {
            received = request as RequestInit;
            const event = {
              captureId: 'cap',
              kind: 'recording',
              sequence: 2,
              eventType: 'completed',
            };
            return new Response(`id: 2\ndata: ${JSON.stringify(event)}\n\n`, {
              headers: { 'Content-Type': 'text/event-stream' },
            });
          },
        },
        {
          method: 'POST',
          path: '/v2/runtime/installations',
          handle: (request) => {
            received = request as RequestInit;
            return Response.json({
              installationId: 'i1',
              requirementId: 'speech-recognition',
              status: 'queued',
              progress: 0,
              createdAt: '2026-01-01T00:00:00Z',
              updatedAt: '2026-01-01T00:00:00Z',
            });
          },
        },
        {
          path: '/v2/runtime/structuring-model-installations/model-1',
          handle: () =>
            Response.json({
              installationId: 'model-1',
              optionId: 'option-1',
              status: 'running',
              progress: 0.5,
              createdAt: '2026-01-01T00:00:00Z',
              updatedAt: '2026-01-01T00:00:00Z',
            }),
        },
        {
          method: 'POST',
          path: '/v2/runtime/structuring-model-installations/model-1/cancel',
          handle: () =>
            Response.json({
              installationId: 'model-1',
              optionId: 'option-1',
              status: 'cancelled',
              progress: 0.5,
              createdAt: '2026-01-01T00:00:00Z',
              updatedAt: '2026-01-01T00:00:00Z',
            }),
        },
      ]),
    );
    const client = new CaptureRuntimeClient({ baseUrl: 43123, transport });
    const events = [];
    for await (const event of client.captureEvents('cap', { lastEventId: 1 }))
      events.push(event);
    expect(events).toHaveLength(1);
    await client.startInstallation('speech-recognition', 'idempotency-1');
    expect(received).toBeDefined();
    expect((await client.getModelInstallation('model-1')).status).toBe(
      'running',
    );
    expect((await client.cancelModelInstallation('model-1')).status).toBe(
      'cancelled',
    );
  });

  it('rejects the renamed schema digest option instead of ignoring it', () => {
    const options = {
      baseUrl: 43123,
      transport: new InMemoryRuntimeTransport([]),
      expectedSchemaSha256: 'a'.repeat(64),
    };
    expect(() => new CaptureRuntimeClient(options)).toThrow(
      'expectedCaptureDocumentSchemaSha256',
    );
  });

  it('installs the structuring model only through model installation', async () => {
    const requested: string[] = [];
    const client = new CaptureRuntimeClient({
      baseUrl: 43123,
      transport: {
        request: (request) => {
          requested.push(request.path);
          return Promise.resolve(Response.json({}));
        },
      },
    });
    // @ts-expect-error -- a general installation does not take the structuring model.
    const modelId: Parameters<CaptureRuntimeClient['startInstallation']>[0] = 'structuring-model';
    await expect(client.startInstallation(modelId, 'model-request')).rejects.toThrow(
      'startModelInstallation',
    );
    expect(requested).toEqual([]);
  });

  it('uninstalls a requirement and checks the requirement it returns', async () => {
    const requirement = {
      requirementId: 'speech-recognition',
      kind: 'speech-recognition',
      displayName: 'Speech recognition',
      status: 'installable',
      requiredFor: ['recording'],
      installStrategy: 'runtime-catalog',
      downloadBytes: 1024,
    };
    let body: Record<string, unknown> = requirement;
    let status = 200;
    const methods: string[] = [];
    const transport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          method: 'DELETE',
          path: '/v2/runtime/requirements/speech-recognition/installation',
          handle: (request) => {
            methods.push(request.method ?? 'GET');
            return Response.json(body, { status });
          },
        },
      ]),
    );
    const client = new CaptureRuntimeClient({
      baseUrl: 43123,
      transport,
      maxRetries: 0,
    });

    await expect(
      client.uninstallRequirement('speech-recognition'),
    ).resolves.toEqual(requirement);
    expect(methods).toEqual(['DELETE']);

    body = { ...requirement, kind: 'stt' };
    await expect(
      client.uninstallRequirement('speech-recognition'),
    ).rejects.toThrow('invalid RuntimeRequirement identity');

    body = { ...requirement, installedAt: '2026-01-01T00:00:00Z' };
    await expect(
      client.uninstallRequirement('speech-recognition'),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);

    body = {
      error: {
        code: 'requirement_in_use',
        message: 'An installation or capture is active.',
        details: { category: 'conflict', retryable: false },
      },
    };
    status = 409;
    await expect(
      client.uninstallRequirement('speech-recognition'),
    ).rejects.toMatchObject({ code: 'requirement_in_use', category: 'conflict' });
  });

  it('keeps source page numbers of the shared page selection like Python', async () => {
    const fixture = sharedPageSelectionFixture();
    const decoded = (await decodeJson(
      new Response(JSON.stringify(fixture.projection)),
      undefined,
      'CaptureOcrProjection',
    )) as { processedPageCount: number; pages: { page: number }[] };
    expect(decoded.processedPageCount).toBe(4);
    expect(decoded.pages.map((item) => item.page)).toEqual(fixture.pdfPageNumbers);

    for (const order of fixture.invalidProjectionPageOrders) {
      const projection = structuredClone(fixture.projection) as {
        pages: { page: number }[];
      };
      projection.pages.forEach((page, index) => {
        page.page = order[index] as number;
      });
      await expect(
        decodeJson(
          new Response(JSON.stringify(projection)),
          undefined,
          'CaptureOcrProjection',
        ),
      ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    }
  });

  it('sends a PDF page selection with the capture start and checks it first', async () => {
    const body = new TextEncoder().encode('abc');
    const digest = createHash('sha256').update(body).digest('hex');
    const ingestion = (received: number, nextChunkIndex: number, status = 'open') => ({
      protocolVersion: '2',
      kind: 'pdf',
      ingestionId: 'ingestion-1',
      status,
      fileName: 'scan.pdf',
      mediaType: 'application/pdf',
      totalBytes: body.byteLength,
      receivedBytes: received,
      contiguousBytes: received,
      nextChunkIndex,
      nextOffset: received,
      sourceSha256: digest,
      finalizedSha256: status === 'ready' ? digest : null,
      expiresAt: '2026-01-01T00:00:00Z',
    });
    const starts: Record<string, unknown>[] = [];
    let opened = 0;
    const transport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          method: 'POST',
          path: '/v2/ingestions',
          handle: () => {
            opened += 1;
            return Response.json(ingestion(0, 0), { status: 201 });
          },
        },
        {
          method: 'PUT',
          path: '/v2/ingestions/ingestion-1/chunks/0',
          handle: () => Response.json(ingestion(body.byteLength, 1)),
        },
        {
          method: 'POST',
          path: '/v2/ingestions/ingestion-1/finalize',
          handle: () => Response.json(ingestion(body.byteLength, 1, 'ready')),
        },
        {
          method: 'POST',
          path: '/v2/captures',
          handle: (request) => {
            starts.push(JSON.parse(String(request.body)) as Record<string, unknown>);
            return Response.json(
              {
                protocolVersion: '2',
                captureId: 'capture-1',
                ingestionId: 'ingestion-1',
                kind: 'pdf',
                status: 'extracting',
                partialRevision: 0,
                lastEventSequence: 0,
                createdAt: '2026-01-01T00:00:00Z',
                updatedAt: '2026-01-01T00:00:00Z',
              },
              { status: 202 },
            );
          },
        },
      ]),
    );
    const client = new CaptureRuntimeClient({ baseUrl: 43123, transport });
    const upload = {
      fileName: 'scan.pdf',
      body,
      mediaType: 'application/pdf',
      sourceKind: 'pdf' as const,
      clientRequestId: 'request-selected-pages',
    };

    await client.startCapture({ ...upload, pdfPageNumbers: [3, 7, 8, 20] });
    await client.startCapture(upload);

    expect(starts[0]?.['pdfPageNumbers']).toEqual([3, 7, 8, 20]);
    expect(starts[1]).not.toHaveProperty('pdfPageNumbers');
    expect(opened).toBe(2);
    for (const pdfPageNumbers of [
      ...sharedPageSelectionFixture().invalidPdfPageNumbers,
      [1.5],
      Array.from({ length: 501 }, (_, index) => index + 1),
    ]) {
      await expect(
        client.startCapture({ ...upload, pdfPageNumbers }),
      ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    }
    expect(opened).toBe(2);
  });

  it('uploads in chunks no larger than the readiness maxChunkBytes', async () => {
    const body = new TextEncoder().encode('a'.repeat(25));
    const digest = createHash('sha256').update(body).digest('hex');
    const ingestion = (received: number, nextChunkIndex: number, status = 'open') => ({
      protocolVersion: '2',
      kind: 'pdf',
      ingestionId: 'ingestion-1',
      status,
      fileName: 'scan.pdf',
      mediaType: 'application/pdf',
      totalBytes: body.byteLength,
      receivedBytes: received,
      contiguousBytes: received,
      nextChunkIndex,
      nextOffset: received,
      sourceSha256: digest,
      finalizedSha256: status === 'ready' ? digest : null,
      expiresAt: '2026-01-01T00:00:00Z',
    });
    const ranges: string[] = [];
    const visited: string[] = [];
    const transport = new InMemoryRuntimeTransport(
      withDiscovery(
        [
          {
            method: 'POST',
            path: '/v2/ingestions',
            handle: () => Response.json(ingestion(0, 0), { status: 201 }),
          },
          {
            method: 'PUT',
            path: /^\/v2\/ingestions\/ingestion-1\/chunks\/\d+$/u,
            handle: (request) => {
              const range = new Headers(request.headers).get('Content-Range') ?? '';
              ranges.push(range);
              const end = Number(/-(\d+)\//u.exec(range)?.[1]) + 1;
              return Response.json(ingestion(end, ranges.length));
            },
          },
          {
            method: 'POST',
            path: '/v2/ingestions/ingestion-1/finalize',
            handle: () => Response.json(ingestion(body.byteLength, ranges.length, 'ready')),
          },
          {
            method: 'POST',
            path: '/v2/captures',
            handle: () =>
              Response.json(
                {
                  protocolVersion: '2',
                  captureId: 'capture-1',
                  ingestionId: 'ingestion-1',
                  kind: 'pdf',
                  status: 'extracting',
                  partialRevision: 0,
                  lastEventSequence: 0,
                  createdAt: '2026-01-01T00:00:00Z',
                  updatedAt: '2026-01-01T00:00:00Z',
                },
                { status: 202 },
              ),
          },
        ],
        visited,
      ),
    );
    const client = new CaptureRuntimeClient({ baseUrl: 43123, transport });

    await client.startCapture({
      fileName: 'scan.pdf',
      body,
      mediaType: 'application/pdf',
      sourceKind: 'pdf',
      clientRequestId: 'request-chunked',
    });

    expect(ranges).toEqual(['bytes 0-9/25', 'bytes 10-19/25', 'bytes 20-24/25']);
    expect(visited.filter((path) => path === '/v2/health/ready')).toHaveLength(1);
  });

  it('deletes an ingestion through its own endpoint', async () => {
    const deleted: string[] = [];
    const transport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          method: 'DELETE',
          path: '/v2/ingestions/ingestion%201',
          handle: (request) => {
            deleted.push(`${request.method ?? 'GET'} ${request.path}`);
            return new Response(null, { status: 204 });
          },
        },
      ]),
    );
    const client = new CaptureRuntimeClient({ baseUrl: 43123, transport });

    await expect(client.deleteIngestion('ingestion 1')).resolves.toBeUndefined();
    expect(deleted).toEqual(['DELETE /v2/ingestions/ingestion%201']);
  });

  it('reads every readiness capability and rejects a field outside the contract', async () => {
    const capabilitySchema = (
      JSON.parse(new TextDecoder().decode(canonicalBundleBytes)) as {
        schemas: { name: string; schema: { properties: Record<string, unknown> } }[];
      }
    ).schemas.find((entry) => entry.name === 'RuntimeCapabilities');
    expect(Object.keys(capabilitySchema?.schema.properties ?? {}).sort()).toEqual(
      Object.keys(ready.capabilities).sort(),
    );
    let body: Record<string, unknown> = ready;
    const transport = new InMemoryRuntimeTransport([
      { path: '/v2/health/ready', handle: () => Response.json(body) },
    ]);
    const client = new CaptureRuntimeClient({ baseUrl: 43123, transport, maxRetries: 0 });

    expect((await client.getReady()).capabilities.supportsProgressiveRecording).toBe(true);

    body = { ...ready, capabilities: { ...ready.capabilities, notInContract: true } };
    await expect(client.getReady()).rejects.toThrow(
      'unknown RuntimeReady capabilities field: notInContract',
    );
    body = { ...ready, capabilities: { ...ready.capabilities, maxChunkBytes: 0 } };
    await expect(client.getReady()).rejects.toThrow('invalid readiness maxChunkBytes');
    // The runtime schema bounds both: at least one mode, at most 4 MiB a chunk.
    body = { ...ready, capabilities: { ...ready.capabilities, maxChunkBytes: 4 * 1024 * 1024 } };
    expect((await client.getReady()).capabilities.maxChunkBytes).toBe(4 * 1024 * 1024);
    body = { ...ready, capabilities: { ...ready.capabilities, maxChunkBytes: 4 * 1024 * 1024 + 1 } };
    await expect(client.getReady()).rejects.toThrow('invalid readiness maxChunkBytes');
    body = { ...ready, capabilities: { ...ready.capabilities, structuringModes: [] } };
    await expect(client.getReady()).rejects.toThrow('invalid readiness structuring modes');
  });

  it('forwards the recording language and expected terms when given', async () => {
    const body = new TextEncoder().encode('abc');
    const digest = createHash('sha256').update(body).digest('hex');
    const ingestion = (received: number, nextChunkIndex: number, status = 'open') => ({
      protocolVersion: '2',
      kind: 'recording',
      ingestionId: 'ingestion-1',
      status,
      fileName: 'listening.mp3',
      mediaType: 'audio/mpeg',
      totalBytes: body.byteLength,
      receivedBytes: received,
      contiguousBytes: received,
      nextChunkIndex,
      nextOffset: received,
      sourceSha256: digest,
      finalizedSha256: status === 'ready' ? digest : null,
      expiresAt: '2026-01-01T00:00:00Z',
    });
    const starts: Record<string, unknown>[] = [];
    const transport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          method: 'POST',
          path: '/v2/ingestions',
          handle: () => Response.json(ingestion(0, 0), { status: 201 }),
        },
        {
          method: 'PUT',
          path: '/v2/ingestions/ingestion-1/chunks/0',
          handle: () => Response.json(ingestion(body.byteLength, 1)),
        },
        {
          method: 'POST',
          path: '/v2/ingestions/ingestion-1/finalize',
          handle: () => Response.json(ingestion(body.byteLength, 1, 'ready')),
        },
        {
          method: 'POST',
          path: '/v2/captures',
          handle: (request) => {
            starts.push(JSON.parse(String(request.body)) as Record<string, unknown>);
            return Response.json(
              {
                protocolVersion: '2',
                captureId: 'capture-1',
                ingestionId: 'ingestion-1',
                kind: 'recording',
                status: 'extracting',
                partialRevision: 0,
                lastEventSequence: 0,
                createdAt: '2026-01-01T00:00:00Z',
                updatedAt: '2026-01-01T00:00:00Z',
              },
              { status: 202 },
            );
          },
        },
      ]),
    );
    const client = new CaptureRuntimeClient({ baseUrl: 43123, transport });
    const upload = {
      fileName: 'listening.mp3',
      body,
      mediaType: 'audio/mpeg',
      sourceKind: 'recording' as const,
      clientRequestId: 'request-spoken-language',
    };

    await client.startCapture({
      ...upload,
      spokenLanguage: 'zh',
      expectedTerms: ['霧禾環', '澄梧塔'],
    });
    await client.startCapture(upload);

    expect(starts[0]?.['spokenLanguage']).toBe('zh');
    expect(starts[0]?.['expectedTerms']).toEqual(['霧禾環', '澄梧塔']);
    expect(starts[1]).not.toHaveProperty('spokenLanguage');
    expect(starts[1]).not.toHaveProperty('expectedTerms');
  });

  it('rejects a tampered contract bundle before parsing operations', async () => {
    const bytes = new TextEncoder().encode('{"tampered":true}');
    const digest = Array.from(
      new Uint8Array(await crypto.subtle.digest('SHA-256', bytes)),
      (byte) => byte.toString(16).padStart(2, '0'),
    ).join('');
    const index = {
      runtimeVersion: RUNTIME_VERSION,
      contractSetVersion: '2',
      surfaces: [{ id: 'v2' }],
      sha256: digest,
      href: `/meta/v2/contracts/sha256/${digest}`,
    };
    const transport = new InMemoryRuntimeTransport([
      { path: '/v2/health/ready', handle: () => Response.json(ready) },
      { path: '/meta/v2/contracts', handle: () => Response.json(index) },
      {
        path: index.href,
        handle: () =>
          new Response(bytes, { headers: { 'X-Contract-SHA256': digest } }),
      },
    ]);
    await expect(
      new CaptureRuntimeClient({
        baseUrl: 43123,
        transport,
        expectedContractSetSha256: digest,
      }).discover(),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
  });

  it('rejects a contract index that carries the retired catalogVersion', async () => {
    const digest = 'a'.repeat(64);
    const index = {
      catalogVersion: '2',
      runtimeVersion: RUNTIME_VERSION,
      contractSetVersion: '2',
      surfaces: [{ id: 'v2' }],
      sha256: digest,
      href: `/meta/v2/contracts/sha256/${digest}`,
      mediaType: 'application/json',
    };
    const transport = new InMemoryRuntimeTransport([
      { path: '/v2/health/ready', handle: () => Response.json(ready) },
      { path: '/meta/v2/contracts', handle: () => Response.json(index) },
    ]);
    await expect(
      new CaptureRuntimeClient({
        baseUrl: 43123,
        transport,
        expectedContractSetSha256: digest,
      }).discover(),
    ).rejects.toThrow(/fields outside the contract index/u);
  });

  it('rejects a content-addressed contract href whose terminal digest differs', async () => {
    const digest = 'a'.repeat(64);
    const index = {
      runtimeVersion: RUNTIME_VERSION,
      contractSetVersion: '2',
      surfaces: [{ id: 'v2' }],
      sha256: digest,
      href: `/meta/v2/contracts/sha256/${'b'.repeat(64)}`,
    };
    const transport = new InMemoryRuntimeTransport([
      { path: '/v2/health/ready', handle: () => Response.json(ready) },
      { path: '/meta/v2/contracts', handle: () => Response.json(index) },
    ]);
    await expect(
      new CaptureRuntimeClient({
        baseUrl: 43123,
        transport,
        expectedContractSetSha256: digest,
      }).discover(),
    ).rejects.toMatchObject({ code: 'incompatible_runtime' });
  });

  it('rejects malformed generated model payloads instead of casting unknown fields', async () => {
    await expect(
      decodeJson(
        new Response(
          JSON.stringify({
            installationId: 'i1',
            optionId: 'o1',
            status: 'queued',
            progress: 0,
            unexpected: true,
          }),
        ),
        undefined,
        'StructuringModelInstallation',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
  });

  it('rejects an inconsistent OCR compute preflight instead of allowing unsafe mode', async () => {
    await expect(
      decodeJson(
        new Response(
          JSON.stringify({
            ...ready,
            ocrCompute: {
              ...ready.ocrCompute,
              mode: 'gpu',
              reasonCode: 'gpu_provider_unavailable',
              userNoticeRequired: true,
              noticeCode: 'ocr_cpu_fallback',
            },
          }),
        ),
        undefined,
        'RuntimeReady',
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
  });

  it('accepts the current provider-unavailable fallback reason', async () => {
    const fallback = {
      ...ready.ocrCompute,
      mode: 'cpu-fallback',
      reasonCode: 'gpu_provider_unavailable',
      userNoticeRequired: true,
      noticeCode: 'ocr_cpu_fallback',
    };
    await expect(
      decodeJson(
        Response.json({ ...ready, ocrCompute: fallback }),
        undefined,
        'RuntimeReady',
      ),
    ).resolves.toMatchObject({ ocrCompute: fallback });
  });

  it('accepts OCR compute preflight for the same runtime minor and rejects other minors', async () => {
    const [majorText, minorText, patchText] = RUNTIME_VERSION.split('.', 3);
    const sameMinorNextPatch = `${majorText}.${minorText}.${Number.parseInt(patchText, 10) + 1}`;
    const nextMinor = `${majorText}.${Number.parseInt(minorText, 10) + 1}.0`;
    const nextMajor = `${Number.parseInt(majorText, 10) + 1}.${minorText}.0`;

    const preflight = {
      ...ready.ocrCompute,
      runtimeVersion: sameMinorNextPatch,
    };
    await expect(
      decodeJson(
        Response.json({ ...ready, ocrCompute: preflight }),
        undefined,
        'RuntimeReady',
      ),
    ).resolves.toMatchObject({ ocrCompute: preflight });

    for (const rejectedVersion of [
      nextMinor,
      nextMajor,
      `${sameMinorNextPatch}-rc.1`,
      `${sameMinorNextPatch}+build.2`,
      'not-a-version',
      '1.2',
    ]) {
      await expect(
        decodeJson(
          Response.json({
            ...ready,
            ocrCompute: {
              ...ready.ocrCompute,
              runtimeVersion: rejectedVersion,
            },
          }),
          undefined,
          'RuntimeReady',
        ),
      ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    }
  });

  it('retries idempotent requests while refusing non-idempotent retries', async () => {
    let readyAttempts = 0;
    const readyTransport = new InMemoryRuntimeTransport([
      {
        path: '/v2/health/ready',
        handle: () => {
          readyAttempts += 1;
          return readyAttempts === 1
            ? new Response(
                JSON.stringify({ error: { code: 'busy', message: 'retry' } }),
                { status: 503 },
              )
            : Response.json(ready);
        },
      },
    ]);
    expect(
      (
        await new CaptureRuntimeClient({
          baseUrl: 43123,
          transport: readyTransport,
          maxRetries: 1,
        }).getReady()
      ).ready,
    ).toBe(true);
    expect(readyAttempts).toBe(2);

    let cancelAttempts = 0;
    const cancelTransport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          method: 'POST',
          path: '/v2/captures/cap/cancel',
          handle: () => {
            cancelAttempts += 1;
            return new Response(
              JSON.stringify({ error: { code: 'busy', message: 'retry' } }),
              { status: 503 },
            );
          },
        },
      ]),
    );
    await expect(
      new CaptureRuntimeClient({
        baseUrl: 43123,
        transport: cancelTransport,
        maxRetries: 2,
      }).cancelCapture('cap'),
    ).rejects.toBeInstanceOf(CaptureRuntimeError);
    expect(cancelAttempts).toBe(1);

    let keyedAttempts = 0;
    const keyedTransport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          method: 'POST',
          path: '/v2/runtime/installations',
          handle: () => {
            keyedAttempts += 1;
            return keyedAttempts === 1
              ? new Response(
                  JSON.stringify({ error: { code: 'busy', message: 'retry' } }),
                  { status: 503 },
                )
              : Response.json({
                  installationId: 'i1',
                  requirementId: 'speech-recognition',
                  status: 'queued',
                  progress: 0,
                  createdAt: '2026-01-01T00:00:00Z',
                  updatedAt: '2026-01-01T00:00:00Z',
                });
          },
        },
      ]),
    );
    await new CaptureRuntimeClient({
      baseUrl: 43123,
      transport: keyedTransport,
      maxRetries: 1,
    }).startInstallation('speech-recognition', 'request-1');
    expect(keyedAttempts).toBe(2);
  });

  it('reconnects SSE streams with the latest Last-Event-ID cursor', async () => {
    let calls = 0;
    const received: string[] = [];
    const transport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          path: '/v2/captures/cap/events',
          handle: (request) => {
            calls += 1;
            received.push(
              new Headers(request.headers).get('Last-Event-ID') ?? '',
            );
            const event =
              calls === 1
                ? { captureId: 'cap', kind: 'recording', sequence: 1, eventType: 'checkpoint' }
                : { captureId: 'cap', kind: 'recording', sequence: 2, eventType: 'completed' };
            return new Response(
              `id: ${event.sequence}\ndata: ${JSON.stringify(event)}\n\n`,
              { headers: { 'Content-Type': 'text/event-stream' } },
            );
          },
        },
      ]),
    );
    const events = [];
    for await (const event of new CaptureRuntimeClient({
      baseUrl: 43123,
      transport,
    }).captureEvents('cap'))
      events.push(event);
    expect(events.map((event) => event.sequence)).toEqual([1, 2]);
    expect(received).toEqual(['', '1']);
  });

  it.each([
    {},
    { elapsedMs: null, stageMs: null },
    { elapsedMs: 0, stageMs: {} },
    { elapsedMs: 1500, stageMs: { inference: 1200 } },
  ])('opens, pulls, and submits strict pull-session batches with optional engine timings %j', async (timings) => {
    const session = {
      protocolVersion: '2',
      sessionId: 'session-1',
      captureId: 'cap',
      sourceSha256: 'a'.repeat(64),
      contractSetSha256: CAPTURE_CONTRACT_SET_SHA256,
      providerCapability: {
        provider: { engine: 'ollama', model: 'model-1', digest: `sha256:${'b'.repeat(64)}`, ...timings },
        schemaDialect: 'https://json-schema.org/draft/2020-12/schema',
      },
      schemaDialect: 'https://json-schema.org/draft/2020-12/schema',
      batchCount: 1,
      nextBatchIndex: 0,
      sessionDigest: 'c'.repeat(64),
      status: 'open',
      createdAt: '2026-01-01T00:00:00Z',
      updatedAt: '2026-01-01T00:00:00Z',
      completedAt: null,
    };
    const batch = {
      protocolVersion: '2',
      sessionId: 'session-1',
      captureId: 'cap',
      batchIndex: 0,
      batchCount: 1,
      sourceSegmentIds: ['segment-1'],
      providerPrompt: { rawSegments: [] },
      providerSchema: { type: 'object' },
      numCtx: 8192,
      numPredict: 256,
      batchDigest: 'd'.repeat(64),
      status: 'ready',
    };
    let openHeaders: Headers | undefined;
    let openBody: Record<string, unknown> | undefined;
    let submitHeaders: Headers | undefined;
    const transport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          method: 'POST',
          path: '/v2/captures/cap/structure/session',
          handle: (request) => {
            openHeaders = new Headers(request.headers);
            openBody = JSON.parse(String(request.body)) as Record<string, unknown>;
            return new Response(JSON.stringify(session), {
              status: 201,
              headers: { 'Content-Type': 'application/json' },
            });
          },
        },
        {
          method: 'GET',
          path: '/v2/captures/cap/structure/session',
          handle: () => Response.json(session),
        },
        {
          method: 'GET',
          path: '/v2/captures/cap/structure/session/batches/0',
          handle: () => Response.json(batch),
        },
        {
          method: 'PUT',
          path: '/v2/captures/cap/structure/session/batches/0',
          handle: (request) => {
            submitHeaders = new Headers(request.headers);
            return Response.json({ ...session, nextBatchIndex: 1, status: 'completed' });
          },
        },
      ]),
    );
    const client = new CaptureRuntimeClient({ baseUrl: 43123, transport });
    const request = {
      protocolVersion: '2' as const,
      profileId: 'qwen3.5-0.8b-structure-v1',
      providerCapability: session.providerCapability,
      schemaDialect: session.schemaDialect,
    };
    await client.openStructuringSession('cap', request, 'session-key');
    expect((await client.openStructuringSession('cap', request, 'session-key')).sessionId).toBe('session-1');
    expect(openHeaders?.get('X-Idempotency-Key')).toBe('session-key');
    // The route names the capture and the header names the request.
    expect(Object.keys(openBody ?? {}).sort()).toEqual([
      'profileId',
      'protocolVersion',
      'providerCapability',
      'schemaDialect',
    ]);
    expect((await client.getStructuringSession('cap')).sessionId).toBe('session-1');
    expect((await client.getStructuringSession('cap')).providerCapability.provider).toEqual(session.providerCapability.provider);
    expect((await client.getStructuringBatch('cap', 0)).batchDigest).toBe(batch.batchDigest);
    const submission: SubmitStructuringBatch = {
      batchDigest: batch.batchDigest,
      blocks: [{ sourceSegmentId: 'segment-1', type: 'paragraph', targetText: 'translated' }],
    };
    await client.submitStructuringBatch('cap', 0, submission, 'batch-key');
    await client.submitStructuringBatch('cap', 0, submission, 'batch-key');
    expect(submitHeaders?.get('X-Idempotency-Key')).toBe('batch-key');
    expect(() => client.openStructuringSession('cap', request, '')).toThrow(
      CaptureRuntimeProtocolError,
    );

    // A variable that satisfies the type can still carry the retired fields.
    openBody = undefined;
    const legacy = {
      ...request,
      captureId: 'cap',
      clientRequestId: 'session-key',
      providerCapability: { ...request.providerCapability, capability: 'capture-structuring' },
    };
    expect(() => client.openStructuringSession('cap', legacy, 'legacy-key')).toThrow(
      'captureId, clientRequestId, providerCapability.capability',
    );
    expect(openBody).toBeUndefined();
  });

  it('rejects extra semantic batch fields before transport and maps keyed conflicts', async () => {
    const transport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          method: 'PUT',
          path: '/v2/captures/cap/structure/session/batches/0',
          handle: () =>
            new Response(
              JSON.stringify({
                error: { code: 'idempotency_conflict', message: 'same key, different body' },
              }),
              { status: 409, headers: { 'Content-Type': 'application/json' } },
            ),
        },
      ]),
    );
    const client = new CaptureRuntimeClient({ baseUrl: 43123, transport });
    await expect(
      Promise.resolve().then(() =>
        client.submitStructuringBatch(
          'cap',
          0,
          {
            batchDigest: 'e'.repeat(64),
            blocks: [
              {
                sourceSegmentId: 'segment-1',
                type: 'paragraph',
                targetText: 'ok',
                sourceText: 'must-not-cross-the-wire',
              },
            ],
          } as never,
          'batch-key',
        ),
      ),
    ).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
    await expect(
      client.submitStructuringBatch(
        'cap',
        0,
        { batchDigest: 'e'.repeat(64), blocks: [{ sourceSegmentId: 'segment-1', type: 'paragraph' }] },
        'batch-key',
      ),
    ).rejects.toMatchObject({ code: 'idempotency_conflict', category: 'remote' });
  });

  it('rejects extra pull-session response fields before exposing decoded data', async () => {
    const transport = new InMemoryRuntimeTransport(
      withDiscovery([
        {
          method: 'GET',
          path: '/v2/captures/cap/structure/session/batches/0',
          handle: () =>
            Response.json({
              protocolVersion: '2',
              sessionId: 'session-1',
              captureId: 'cap',
              batchIndex: 0,
              batchCount: 1,
              sourceSegmentIds: ['segment-1'],
              providerPrompt: {},
              providerSchema: {},
              numCtx: 1,
              numPredict: 1,
              batchDigest: 'e'.repeat(64),
              status: 'ready',
              unexpected: true,
            }),
        },
      ]),
    );
    const client = new CaptureRuntimeClient({ baseUrl: 43123, transport });
    await expect(client.getStructuringBatch('cap', 0)).rejects.toBeInstanceOf(
      CaptureRuntimeProtocolError,
    );
  });
});

describe('structuring model options', () => {
  const option = {
    optionId: 'qwen3.5-0.8b-v1',
    displayName: 'Qwen 3.5 0.8B',
    modelReference: 'qwen3.5:0.8b',
    downloadBytes: 1024,
    profileId: 'qwen3.5-0.8b-structure-v1',
    profileSpecSha256: 'b'.repeat(64),
    status: 'not-installed',
  };

  it('decodes each option in its current shape', async () => {
    const decoded = await decodeJson<{ items: unknown[] }>(
      Response.json({ catalogSha256: 'a'.repeat(64), items: [option] }),
      undefined,
      'StructuringModelOptions',
    );
    expect(decoded.items).toEqual([option]);
  });

  it('rejects an option that carries the retired expectedBytes', async () => {
    const { downloadBytes, ...rest } = option;
    await expect(
      decodeJson(
        Response.json({
          catalogSha256: 'a'.repeat(64),
          items: [{ ...rest, expectedBytes: downloadBytes }],
        }),
        undefined,
        'StructuringModelOptions',
      ),
    ).rejects.toThrow('unknown StructuringModelOption field: expectedBytes');
  });
});

describe('response field lists follow the contract set', () => {
  // The codec rejects unknown top-level fields, so a field the runtime adds to
  // a response model must reach the codec's list in the same change.
  const schemas = new Map(
    (
      JSON.parse(new TextDecoder().decode(canonicalBundleBytes)) as {
        schemas: { name: string; schema: { properties: Record<string, unknown> } }[];
      }
    ).schemas.map((entry) => [entry.name, entry.schema]),
  );
  const contractNames: Record<RuntimeResponseModel, string> = {
    RuntimeReady: 'RuntimeReady',
    RuntimeRequirement: 'RuntimeRequirement',
    RuntimeRequirements: 'RuntimeRequirements',
    RuntimeInstallation: 'RuntimeInstallation',
    RuntimeInstallations: 'RuntimeInstallations',
    StructuringModelInstallation: 'StructuringModelInstallation',
    StructuringModelOptions: 'StructuringModelOptions',
    StructuringModelOption: 'StructuringModelOption',
    RawCapture: 'RawCapture',
    CaptureOcrProjection: 'CaptureOcrProjection',
    CaptureDocument: 'CaptureDocument',
    CaptureOperation: 'CaptureOperation',
    Ingestion: 'Ingestion',
    PartialCapture: 'PartialCapture',
    CaptureResult: 'CaptureResult',
    StructuringSession: 'StructuringSession',
    StructuringBatch: 'StructuringBatch',
  };

  it.each(Object.entries(contractNames) as [RuntimeResponseModel, string][])(
    'accepts every field of %s and requires none outside it',
    async (model, contractName) => {
      const schema = schemas.get(contractName);
      expect(schema, contractName).toBeDefined();
      const fields = Object.keys(schema!.properties);
      // Every field is present, so only value checks may still reject it.
      const body = Object.fromEntries(fields.map((field) => [field, null]));
      const failure = await decodeJson(Response.json(body), undefined, model).then(
        () => undefined,
        (error: unknown) => error as Error,
      );
      expect(failure?.message ?? '').not.toMatch(/unknown \w+ field|without required field/u);

      await expect(
        decodeJson(Response.json({ ...body, notInContract: null }), undefined, model),
      ).rejects.toThrow(`unknown ${model} field: notInContract`);
    },
  );
});


it('preserves observed Ollama device provenance while decoding a document', async () => {
  const engine = {
    engine: 'ollama',
    model: 'example',
    digest: `sha256:${'a'.repeat(64)}`,
  };
  const document = {
    schemaVersion: '2',
    source: { fileName: 'example.pdf', mediaType: 'application/pdf', bytes: 1, sha256: 'b'.repeat(64) },
    rawSegments: [{ segmentId: 's1', order: 0, locator: { kind: 'page', page: 1 }, text: 'text' }],
    blocks: [{ blockId: 'b1', order: 0, sourceSegmentId: 's1', type: 'paragraph', locator: { kind: 'page', page: 1 }, sourceText: 'text', targetText: 'text' }],
    sourceText: 'text',
    targetText: 'text',
    extractionEngine: engine,
    structuringEngine: { ...engine, device: 'cuda', deviceName: 'GPU example' },
    createdAt: '2026-01-01T00:00:00Z',
    completedAt: '2026-01-01T00:00:01Z',
  } satisfies CaptureDocument;
  const decoded = await decodeJson<CaptureDocument>(
    Response.json(document),
    undefined,
    'CaptureDocument',
  );
  expect(decoded.structuringEngine).toEqual(document.structuringEngine);
  const empty = { ...document, rawSegments: [], blocks: [], sourceText: '', targetText: '', structuringEngine: null };
  await expect(decodeJson(Response.json(empty), undefined, 'CaptureDocument')).resolves.toEqual(empty);
  for (const invalid of [
    { ...empty, structuringEngine: engine },
    { ...document, structuringEngine: null },
    { ...document, sourceText: '' },
    { ...empty, targetText: 'unexpected' },
  ]) {
    await expect(decodeJson(Response.json(invalid), undefined, 'CaptureDocument')).rejects.toBeInstanceOf(CaptureRuntimeProtocolError);
  }
});

describe('a pull session names the device its provider ran on', () => {
  const provider = {
    engine: 'ollama',
    model: 'model-1',
    digest: `sha256:${'b'.repeat(64)}`,
  };
  const decode = (extra: Record<string, unknown>) =>
    decodeJson<StructuringSession>(
      Response.json({
        protocolVersion: '2',
        sessionId: 'session-1',
        captureId: 'cap',
        sourceSha256: 'a'.repeat(64),
        contractSetSha256: CAPTURE_CONTRACT_SET_SHA256,
        providerCapability: {
          provider: { ...provider, ...extra },
          schemaDialect: 'https://json-schema.org/draft/2020-12/schema',
        },
        schemaDialect: 'https://json-schema.org/draft/2020-12/schema',
        batchCount: 1,
        nextBatchIndex: 0,
        sessionDigest: 'c'.repeat(64),
        status: 'open',
        createdAt: '2026-01-01T00:00:00Z',
        updatedAt: '2026-01-01T00:00:00Z',
        completedAt: null,
      }),
      undefined,
      'StructuringSession',
    );

  it.each([
    { device: null, deviceName: null },
    { device: 'cuda', deviceName: 'GPU example' },
    { device: 'cpu', deviceName: null },
    {},
  ])('keeps the provider device fields %j', async (extra) => {
    const decoded = await decode(extra);
    expect(decoded.providerCapability.provider).toEqual({ ...provider, ...extra });
  });

  it.each([{ deviceName: '' }, { deviceName: 5 }, { deviceName: ['GPU example'] }])(
    'rejects an invalid provider device name %j',
    async (extra) => {
      await expect(decode(extra)).rejects.toThrow(
        'invalid StructuringSession provider deviceName',
      );
    },
  );
});

describe('a start whose response was lost', () => {
  const body = new TextEncoder().encode('audio');
  const digest = createHash('sha256').update(body).digest('hex');
  const replacement = (status: 'open' | 'ready', received: number, fileName = 'meeting.m4a') => ({
    protocolVersion: '2',
    kind: 'recording',
    ingestionId: 'ingestion-new',
    status,
    fileName,
    mediaType: 'audio/mp4',
    totalBytes: body.byteLength,
    receivedBytes: received,
    contiguousBytes: received,
    nextChunkIndex: received > 0 ? 1 : 0,
    nextOffset: received,
    sourceSha256: digest,
    finalizedSha256: status === 'ready' ? digest : null,
    expiresAt: '2026-01-01T00:00:00Z',
  });
  const originalSource = {
    sha256: digest,
    fileName: 'meeting.m4a',
    mediaType: 'audio/mp4',
    bytes: body.byteLength,
  };
  const original = (overrides: Record<string, unknown> = {}) => ({
    protocolVersion: '2',
    captureId: 'capture-original',
    ingestionId: 'ingestion-original',
    kind: 'recording',
    status: 'completed',
    partialRevision: 2,
    lastEventSequence: 7,
    source: originalSource,
    createdAt: '2026-01-01T00:00:00Z',
    updatedAt: '2026-01-01T00:01:00Z',
    completedAt: '2026-01-01T00:01:00Z',
    ...overrides,
  });
  const problem = (status: number, code: string) =>
    Response.json({ error: { code, message: code } }, { status });
  const mismatch = () => problem(409, 'capture_ingestion_mismatch');
  const upload = {
    fileName: 'meeting.m4a',
    body,
    mediaType: 'audio/mp4',
    sourceKind: 'recording' as const,
    clientRequestId: 'recording-reference-1',
  };
  const cleanup = 'DELETE /v2/ingestions/ingestion-new';
  const lookupLine = 'GET /v2/captures/by-client-request-id';

  interface RuntimeScript {
    readonly start: (request: RuntimeTransportRequest) => Response;
    readonly lookup?: (request: RuntimeTransportRequest) => Response;
    readonly deleteIngestion?: () => Response;
    readonly chunk?: () => Response;
    readonly finalize?: () => Response;
    /** The open returns the earlier, already uploaded ingestion of this request id. */
    readonly reused?: boolean;
    /** The file name the runtime echoes for the new ingestion. */
    readonly echoedFileName?: string;
    readonly maxRetries?: number;
  }

  function runtime(script: RuntimeScript) {
    const log: string[] = [];
    const headers: Record<string, string | null> = {};
    const signals: Record<string, AbortSignal | undefined> = {};
    const starts: Record<string, unknown>[] = [];
    const record = (request: RuntimeTransportRequest) => {
      const line = `${request.method ?? 'GET'} ${request.path}`;
      log.push(line);
      headers[line] = new Headers(request.headers).get('X-Idempotency-Key');
      signals[line] = request.signal;
    };
    const route = (
      method: RuntimeTransportRequest['method'],
      path: string | RegExp,
      handle: (request: RuntimeTransportRequest) => Response,
    ) => ({
      method,
      path,
      handle: (request: RuntimeTransportRequest) => {
        record(request);
        return handle(request);
      },
    });
    const size = body.byteLength;
    const transport = new InMemoryRuntimeTransport(
      withDiscovery([
        route('POST', '/v2/ingestions', () =>
          Response.json(
            script.reused
              ? replacement('ready', size, script.echoedFileName)
              : replacement('open', 0, script.echoedFileName),
            { status: 201 },
          ),
        ),
        route('PUT', '/v2/ingestions/ingestion-new/chunks/0', () =>
          script.chunk?.() ?? Response.json(replacement('open', size, script.echoedFileName)),
        ),
        route('POST', '/v2/ingestions/ingestion-new/finalize', () =>
          script.finalize?.() ??
          Response.json(replacement('ready', size, script.echoedFileName)),
        ),
        route('POST', '/v2/captures', (request) => {
          starts.push(JSON.parse(String(request.body)) as Record<string, unknown>);
          return script.start(request);
        }),
        route(
          'GET',
          '/v2/captures/by-client-request-id',
          (request) => script.lookup?.(request) ?? problem(404, 'capture_not_found'),
        ),
        route(
          'DELETE',
          /^\/v2\/(?:ingestions|captures)\//u,
          () => script.deleteIngestion?.() ?? new Response(null, { status: 204 }),
        ),
      ]),
    );
    const client = new CaptureRuntimeClient({
      baseUrl: 43123,
      transport,
      maxRetries: script.maxRetries ?? 0,
    });
    return { client, log, headers, signals, starts };
  }

  const failureOf = (promise: Promise<unknown>) => promise.catch((error: unknown) => error);

  it('asks for speech recognition on the GPU only when told', async () => {
    const { client, starts } = runtime({
      start: () =>
        Response.json(
          original({ status: 'queued', ingestionId: 'ingestion-new', completedAt: null }),
          { status: 202 },
        ),
    });

    await client.startCapture({ ...upload, requireSpeechRecognitionGpu: true });
    await client.startCapture({ ...upload, requireSpeechRecognitionGpu: false });
    await client.startCapture(upload);

    expect(starts[0]?.['requireSpeechRecognitionGpu']).toBe(true);
    expect(starts[1]).not.toHaveProperty('requireSpeechRecognitionGpu');
    expect(starts[2]).not.toHaveProperty('requireSpeechRecognitionGpu');
  });

  it('returns the earlier capture and deletes only the refused ingestion', async () => {
    const { client, log, headers, signals } = runtime({
      start: mismatch,
      lookup: () => Response.json(original()),
    });

    const operation = await client.startCapture(upload);

    expect(operation.captureId).toBe('capture-original');
    expect(operation.status).toBe('completed');
    expect(log).toEqual([
      'POST /v2/ingestions',
      'PUT /v2/ingestions/ingestion-new/chunks/0',
      'POST /v2/ingestions/ingestion-new/finalize',
      'POST /v2/captures',
      lookupLine,
      cleanup,
    ]);
    expect(headers['POST /v2/captures']).toBe('recording-reference-1');
    expect(headers[lookupLine]).toBe('recording-reference-1');
    expect(signals[cleanup]).toBeUndefined();
  });

  it('accepts the file name the runtime trimmed', async () => {
    const { client } = runtime({ start: mismatch, lookup: () => Response.json(original()) });

    await expect(
      client.startCapture({ ...upload, fileName: ' meeting.m4a ' }),
    ).resolves.toMatchObject({ captureId: 'capture-original' });
  });

  it.each([
    ['answers 503', () => problem(503, 'internal_error')],
    [
      'fails to connect',
      () => {
        throw new TypeError('fetch failed');
      },
    ],
  ])('keeps the recovered capture when the cleanup %s, and tries it once', async (_name, fail) => {
    const { client, log } = runtime({
      start: mismatch,
      lookup: () => Response.json(original({ status: 'extracting', completedAt: null })),
      deleteIngestion: fail,
      maxRetries: 2,
    });

    await expect(client.startCapture(upload)).resolves.toMatchObject({
      captureId: 'capture-original',
      status: 'extracting',
    });
    expect(log.filter((line) => line === cleanup)).toEqual([cleanup]);
  });

  it.each([
    ['a missing ingestion', 404, 'ingestion_not_found'],
    ['an invalid request', 422, 'validation_error'],
  ])('deletes its new ingestion when the runtime refuses the start for %s', async (_name, status, code) => {
    const { client, log } = runtime({ start: () => problem(status, code) });

    const failure = await failureOf(client.startCapture(upload));

    expect(failure).toBeInstanceOf(CaptureRemoteError);
    expect((failure as CaptureRemoteError).code).toBe(code);
    expect(log.slice(3)).toEqual(['POST /v2/captures', cleanup]);
  });

  it.each([
    ['an ordinary conflict', () => problem(409, 'idempotency_conflict'), 'idempotency_conflict'],
    ['a server failure', () => problem(500, 'internal_error'), 'internal_error'],
    [
      'a lost response',
      () => {
        throw new CaptureTransportError('Capture Runtime transport request failed.');
      },
      'transport_error',
    ],
  ])('keeps the ingestion after %s of the start, which a capture may use', async (_name, start, code) => {
    const { client, log } = runtime({ start });

    const failure = await failureOf(client.startCapture(upload));

    expect(failure).not.toBeInstanceOf(CaptureRecoveryError);
    expect((failure as CaptureRuntimeError).code).toBe(code);
    expect(log.slice(3)).toEqual(['POST /v2/captures']);
  });

  it.each([
    ['an ordinary conflict of the start', { start: () => problem(409, 'idempotency_conflict') }],
    ['a refused start', { start: () => problem(422, 'validation_error') }],
    [
      'a failed finalize',
      {
        start: () => problem(500, 'internal_error'),
        finalize: () => problem(422, 'validation_error'),
      },
    ],
  ])('never deletes an ingestion the open reused, after %s', async (_name, script) => {
    const { client, log } = runtime({ ...script, reused: true });

    await expect(client.startCapture(upload)).rejects.toBeInstanceOf(CaptureRemoteError);
    expect(log).not.toContain('PUT /v2/ingestions/ingestion-new/chunks/0');
    expect(log.some((line) => line.startsWith('DELETE'))).toBe(false);
  });

  it.each([
    ['chunk', { chunk: mismatch }],
    ['finalize', { finalize: mismatch }],
  ])('does not recover a mismatch the %s answers, and deletes its new ingestion', async (_name, script) => {
    const { client, log } = runtime({ start: () => problem(500, 'never sent'), ...script });

    const failure = await failureOf(client.startCapture(upload));

    expect(failure).not.toBeInstanceOf(CaptureRecoveryError);
    expect((failure as CaptureRemoteError).code).toBe('capture_ingestion_mismatch');
    expect(log).not.toContain('POST /v2/captures');
    expect(log).not.toContain(lookupLine);
    expect(log[log.length - 1]).toBe(cleanup);
  });

  it.each([
    ['answers 500', () => problem(500, 'internal_error')],
    [
      'fails to connect',
      () => {
        throw new TypeError('fetch failed');
      },
    ],
  ])('keeps the start failure when the cleanup %s', async (_name, fail) => {
    const { client, log } = runtime({
      start: () => problem(422, 'validation_error'),
      deleteIngestion: fail,
    });

    await expect(client.startCapture(upload)).rejects.toMatchObject({ code: 'validation_error' });
    expect(log[log.length - 1]).toBe(cleanup);
  });

  it('passes an authentication failure of the start through without a lookup', async () => {
    const { client, log } = runtime({ start: () => problem(401, 'unauthorized') });

    await expect(client.startCapture(upload)).rejects.toBeInstanceOf(
      CaptureAuthenticationError,
    );
    expect(log).not.toContain(lookupLine);
  });

  it('passes an authentication failure of the lookup through after the cleanup', async () => {
    const { client, log } = runtime({ start: mismatch, lookup: () => problem(401, 'unauthorized') });

    const failure = await failureOf(client.startCapture(upload));

    expect(failure).toBeInstanceOf(CaptureAuthenticationError);
    expect(failure).not.toBeInstanceOf(CaptureRecoveryError);
    expect(log.slice(-2)).toEqual([lookupLine, cleanup]);
  });

  it.each([
    ['is gone', () => problem(404, 'capture_not_found'), 'capture_not_found', undefined],
    ['fails', () => problem(503, 'runtime_unavailable'), 'runtime_unavailable', undefined],
    [
      'is gone and the cleanup fails',
      () => problem(404, 'capture_not_found'),
      'capture_not_found',
      () => problem(500, 'internal_error'),
    ],
  ])('reports a recovery failure when the lookup %s', async (_name, lookup, lookupCode, deleteIngestion) => {
    const { client, log } = runtime({ start: mismatch, lookup, deleteIngestion });

    const failure = await failureOf(client.startCapture(upload));

    expect(failure).toBeInstanceOf(CaptureRecoveryError);
    const recovery = failure as CaptureRecoveryError;
    expect(recovery.code).toBe('capture_recovery_failed');
    expect(recovery.conflict.code).toBe('capture_ingestion_mismatch');
    expect((recovery.lookupError as CaptureRuntimeError).code).toBe(lookupCode);
    expect(log.filter((line) => line === 'POST /v2/captures')).toHaveLength(1);
    expect(log[log.length - 1]).toBe(cleanup);
  });

  it.each([
    ['different content', { source: { ...originalSource, sha256: 'c'.repeat(64) } }, undefined],
    ['a different size', { source: { ...originalSource, bytes: body.byteLength + 1 } }, undefined],
    ['a different file name', { source: { ...originalSource, fileName: 'other.m4a' } }, undefined],
    ['a different media type', { source: { ...originalSource, mediaType: 'audio/mpeg' } }, undefined],
    ['a different source kind', { kind: 'pdf' }, undefined],
    ['no source', { source: null }, undefined],
    [
      'the name the runtime echoed but not the upload’s',
      { source: { ...originalSource, fileName: 'other.m4a' } },
      'other.m4a',
    ],
  ])('refuses a capture with %s and deletes the refused ingestion', async (_name, overrides, echoedFileName) => {
    const { client, log } = runtime({
      start: mismatch,
      lookup: () => Response.json(original(overrides)),
      echoedFileName,
    });

    const failure = await failureOf(client.startCapture(upload));

    expect(failure).toBeInstanceOf(CaptureRecoveryError);
    expect((failure as CaptureRecoveryError).conflict.code).toBe('capture_ingestion_mismatch');
    expect((failure as CaptureRecoveryError).lookupError).toBeUndefined();
    expect(log.slice(4)).toEqual([lookupLine, cleanup]);
  });

  it('still refuses another source when the cleanup fails', async () => {
    const { client, log } = runtime({
      start: mismatch,
      lookup: () => Response.json(original({ source: { ...originalSource, bytes: 1 } })),
      deleteIngestion: () => problem(500, 'internal_error'),
    });

    await expect(client.startCapture(upload)).rejects.toBeInstanceOf(CaptureRecoveryError);
    expect(log[log.length - 1]).toBe(cleanup);
  });

  it.each(['ingestion-new', 'INGESTION-NEW'])(
    'does not delete the ingestion the runtime names as the original (%s)',
    async (ingestionId) => {
      const { client, log } = runtime({
        start: mismatch,
        lookup: () => Response.json(original({ ingestionId })),
      });

      await expect(client.startCapture(upload)).rejects.toBeInstanceOf(CaptureRecoveryError);
      expect(log.some((line) => line.startsWith('DELETE'))).toBe(false);
    },
  );

  it('passes an abort during the lookup through and cleans up without the signal', async () => {
    const controller = new AbortController();
    const aborted = new DOMException('The operation was aborted.', 'AbortError');
    const { client, log, signals } = runtime({
      start: mismatch,
      lookup: () => {
        controller.abort();
        throw aborted;
      },
    });

    await expect(client.startCapture({ ...upload, signal: controller.signal })).rejects.toBe(
      aborted,
    );
    expect(log.filter((line) => line === 'POST /v2/captures')).toHaveLength(1);
    expect(log[log.length - 1]).toBe(cleanup);
    expect(signals[lookupLine]).toBe(controller.signal);
    expect(signals[cleanup]).toBeUndefined();
  });

  it('reports a failed lookup as a recovery failure even if the caller aborts during the cleanup', async () => {
    const controller = new AbortController();
    const { client } = runtime({
      start: mismatch,
      lookup: () => problem(503, 'runtime_unavailable'),
      deleteIngestion: () => {
        controller.abort();
        return new Response(null, { status: 204 });
      },
    });

    await expect(
      client.startCapture({ ...upload, signal: controller.signal }),
    ).rejects.toBeInstanceOf(CaptureRecoveryError);
  });

  it('finds and deletes a capture by its client request id', async () => {
    const { client, log, headers } = runtime({
      start: () => problem(500, 'internal_error'),
      lookup: () => Response.json(original({ status: 'failed', completedAt: null })),
    });

    await expect(
      client.getCaptureByClientRequestId('recording-reference-1'),
    ).resolves.toMatchObject({ captureId: 'capture-original', status: 'failed' });
    await expect(
      client.deleteCaptureByClientRequestId('recording-reference-1'),
    ).resolves.toBeUndefined();
    expect(log).toEqual([lookupLine, 'DELETE /v2/captures/by-client-request-id']);
    expect(headers[lookupLine]).toBe('recording-reference-1');
    expect(headers['DELETE /v2/captures/by-client-request-id']).toBe('recording-reference-1');
  });
});
